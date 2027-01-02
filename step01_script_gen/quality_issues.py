"""Unified structured quality issues for Step01.

Rule version is intentionally explicit: reports produced by older rules must be
re-checked even when the script revision is unchanged.
"""
from __future__ import annotations

from shared.config import DURATION_MIN_SEC, DURATION_MAX_SEC
# WP5（2026-12-10）去硬编码：时长授权的帧步长跟随合并/动效统一帧率
# （shared.media_contract.MERGE_FPS，默认 24），不再写裸 24.0。
from shared.media_contract import MERGE_FPS as _MERGE_FPS

import contextlib
import difflib
import io
import re

from shared import motion_segments as _ms
from dataclasses import dataclass, field

from step01_script_gen.subject_attribution import leading_named_span

RULE_VERSION = "2026-11-14.2"
RULE_IMPLEMENTATION = "evidence-gated-writes-v1"


def _compute_rule_source_fingerprint(*, director: bool = False) -> str:
    """**判定版本**指纹：决定「什么算 blocking / 什么能修 / 旧报告是否仍然有效」.

    只有会改变旧报告有效性的代码才进这里。**生成/修复提示词不进**——改提示词
    改变的是 script 内容，而内容变化已被 `script_revision` 覆盖，把它塞进来只会
    让门禁无谓失效（见 `_compute_prompt_source_fingerprint`）。

    归一化口径（2026-11-28 O2）：整文件条目走 `_module_ast_digest`（AST 归一化），
    因此**改注释 / 空行 / CRLF↔LF 不再让指纹漂移**；改任何条件、阈值、正则、词表、
    字面量或函数逻辑，AST 必然改变。每个文件先混入其相对路径——规则换文件名也算变更。
    """
    import hashlib
    from pathlib import Path

    root = Path(__file__).resolve().parent
    project = root.parent
    files = [
        root / "quality_issues.py",
        root / "rule_registry.py",
        # 2026-09-27（复核 1-3）：kf ↔ 时段覆盖的**唯一判据**。质量门的新 blocking
        # `kf_segment_missing` 完全由它决定——只改覆盖判据（不动 quality_issues.py）
        # 时，旧报告必须失效，否则会被复用。
        root / "kf_coverage.py",
        root / "state_updates.py",
        root / "validation.py",
        root / "timecode.py",
        root / "split_visuals.py",
        # v6.83（二次审核发现 6）：这三份 shared 实现 + 文本 schema 直接决定
        # 「什么算 blocking / 事件表怎么校验 / 时间字段谁能写」，却不在指纹里
        # ——只改它们而不动 step01 目录，旧报告会被错误地当成仍然有效。
        # v6.111（审核 P2-5）：这三份**直接决定「什么算 blocking / 什么能修」**，
        # 却不在指纹里——改了检测器或审计实现，旧质量报告/审计结论会被错误地
        # 当成仍然有效。
        root / "cross_field_checks.py",
        # U2（2026-11-09）：运镜/状态判据拆到独立模块——只改提取与冲突判定
        # （主体/否定/分段/实体匹配）也必须让旧报告失效。
        root / "continuity_semantics.py",
        root / "kf_structural_guard.py",
        root / "subject_attribution.py",
        root / "weapon_states.py",
        # v6.112：约束框架的版本索引——决定「哪些约束在跑、跑的是哪一版」，
        # 与下面的 constraints/ 目录同为判定实现。
        root / "rules_index.py",
        # 跨章交接门禁（前章身份、否定与拾回时序）与台账身份/增量关联口径决定 blocking，
        # 改动后旧报告必须失效：纳入闭包。
        root / "chapter_handoff.py",
        project / "shared" / "speech_execution.py",
        project / "shared" / "shot_ledger.py",
        project / "shared" / "motion_segments.py",
        project / "shared" / "quality_gate.py",
        project / "shared" / "semantic_barrier.py",
        project / "_text_gen" / "deepseek_schema.py",
        # 2026-11-14 Step C：脚本级确定性预检（C1/C4/C5/C6/C7）与矛盾词表进入
        # 主质量门后，它们就是「什么算 blocking / 什么能修」的一部分——只改判据
        # 而不改本文件时，旧质量报告/审计必须失效，否则会被错误复用。
        project / "shared" / "script_preflight.py",
        # S03 跨镜空间契约判据：改动即改变 blocking 口径，旧报告必须失效
        project / "shared" / "spatial_contract.py",
        project / "shared" / "frame_spec.py",
        project / "shared" / "prompt_contradiction.py",
        project / "shared" / "prompt_contradiction_lexicon.py",
    ]
    # v6.112（总计划 §1.3 / 审核 P2-5 后半段）：判定实现还有两处成建制的目录——
    # `constraints/`（70+ 条硬修复 + engine + rules_index）与 `prompt_semantic/`
    # （关键词表，如 STRONG_INJURY_ANCHORS）。它们直接决定告警与阻塞口径，
    # 此前不在指纹里：**只改判定、不改内容**的改动（例如某条约束改为只降级不写入）
    # 会让旧报告/旧审计被错误地复用。按目录整体纳入，避免以后逐条往清单里补。
    # R4-2.1（2026-12-06）：validation.py 拆分为 validation_parts/ 后，全部判定
    # 逻辑搬入该目录——**必须同步纳入闭包**，严禁拆文件导致规则指纹漏覆盖
    # （`validation.py` 门面本身保留在上方 files 清单里，门面 re-export 表变化也算变更）。
    # R4-2.2/R4-2.3/R4-2.4：plan_feasibility.py / outline.py / plan_content_repair.py
    # 分别拆入 plan_feasibility_parts/、outline_parts/、plan_content_repair_parts/，
    # 同理纳入；对应门面已在上方 files 清单里。
    # Phase 2（2026-12-07）：规划层收拢为单一 lightweight_plan——`outline_parts/` 与
    # `plan_content_repair_parts/` 已随内容核验/重规划分支退役删除，不再纳入闭包。
    for _sub in ("constraints", "prompt_semantic", "validation_parts",
                 "plan_feasibility_parts"):
        _dir = root / _sub
        if _dir.is_dir():
            files.extend(p for p in sorted(_dir.rglob("*.py")) if p.is_file())
    if director:
        files.extend((root / "director_projection.py",
                      root / "director_attire_closure.py",
                      project / "step01_v2" / "handoff_evidence.py",
                      project / "shared" / "director_timeline.py",
                      project / "step01_v2" / "source_placement.py",
                      project / "step01_v2" / "source_placement_review.py",
                      project / "step01_v2" / "native_placement.py",
                      project / "step01_v2" / "frame_subject_contract.py",
                      project / "step01_v2" / "roster_scope.py",
                      project / "step01_v2" / "first_frame_timing.py",
                      project / "step01_v2" / "compiler.py",
                      project / "step01_v2" / "chapter.py"))
    digest = hashlib.sha256()
    for path in files:
        # 2026-11-28 O2：此前是 `path.read_bytes()` 整文件字节哈希——改一句注释、
        # 空行数或 CRLF↔LF 都会让指纹漂移，逼所有已采纳正式章重刷门禁
        # （`c957006` 就是这类事故）。现在改为 AST 归一化，并混入相对路径：
        # 同一份规则换个文件名同样算规则源变更。
        try:
            rel = path.relative_to(project).as_posix()
        except ValueError:
            rel = path.name
        digest.update(rel.encode("utf-8"))
        digest.update(_module_ast_digest(path))
    # 2026-10-31 S10R：**跨阶段解耦**。`shared/style_prefix.py` 与
    # `shared/vimax_bridge.py` 同时承载 Step 02a/02b 逻辑（后者 4000+ 行几乎全是
    # 生图/二修），整文件哈希会让任何下游修复都把已采纳的 Step 01 报告判失效。
    # 只纳入 Step 01 **实际调用**的判定函数及其模块级依赖闭包（AST 提取）。
    for module_path, names in (
        (project / "shared" / "style_prefix.py", _STEP01_STYLE_PREFIX_SYMBOLS),
        (project / "shared" / "vimax_bridge.py", _STEP01_VIMAX_BRIDGE_SYMBOLS),
        (project / "shared" / "video_media_plan.py", _STEP01_VIDEO_MEDIA_PLAN_SYMBOLS),
        *(((project / "step01_v2" / "frame_protocol.py", ("parse_handoff_marks",)),) if director else ()),
    ):
        digest.update(_module_symbol_digest(module_path, names))
    return digest.hexdigest()[:16]


# Step 01 实际消费的符号（grep step01_script_gen 的 import/属性访问得出）。
# 新增 Step 01 侧调用时必须同步这里，否则改动不会让旧报告失效。
#
# 2026-11-28 O2：`inject_global_config_into_script` 已移出清单（非阻断展示元数据）。
# 取证：
#   - 它只写 script 顶层的展示/渲染元数据（resolution/ratio/fps/render_style/
#     global_lighting/negative_prompt），没有任何约束或质量判据读这些字段；
#   - 唯一的结构性消费方 `validation.py` 只在字段**缺失**时打 WARN（非阻断），
#     `main.py` 仅把值打印到控制台，`validate_fps_consistency` 也只是 print WARN；
#   - 其 AST 闭包会卷入 `get_global_render_config` / `_GLOBAL_RENDER_DEFAULTS` /
#     `frame_canvas_ratio`——于是「只改下游渲染配置」就让所有已采纳章的 Step01
#     报告失效（`6a4a3e7` 从 `46f3bc7a10e6b3b4` 漂到 `ee3a664ccfefb5ca` 的精确根因）。
# 因此它不属于「什么算 blocking」。若将来有确定性判据读取这些字段，必须把它加回
# 清单并补一条用例（`tests/step01_script_gen/test_rule_fingerprint_hygiene.py`
# 已锁死当前口径）。
_STEP01_VIDEO_MEDIA_PLAN_SYMBOLS = (
    "KF_GATE_MODE_ENV",
    "VALID_KF_GATE_MODES",
    "active_kf_gate_mode",
)

_STEP01_STYLE_PREFIX_SYMBOLS = (
    "sanitize_script_shots",
    "validate_sensitive_words",
    "sanitize_prompt",
    "detect_lf_midstate",
    "detect_ff_multi_action",
    "normalize_ff_desc",
    "validate_fps_consistency",
    "is_empty_scene",
)
_STEP01_VIMAX_BRIDGE_SYMBOLS = (
    "_extract_char_layout",
    "_LF_GAZE_TYPO",
)


def _module_ast_digest(module_path, *, omit_prefixes=()) -> bytes:
    """整文件 **AST 归一化**摘要：免疫注释、空行、CRLF/LF 与行尾空白差异.

    保留规范 AST（`_canonical_ast_text`）里的一切逻辑结构、常量、正则与词表；
    **docstring 属于字符串字面量，会被保留**（保守口径：改文档字符串也算判定源码变了）。
    文件缺失/不可解析返回固定标记（删除即变更），不静默沿用旧值；
    标记不含路径，保证同一内容在不同机器/目录下算出同一摘要。
    """
    import ast
    import hashlib
    from pathlib import Path

    try:
        # utf-8-sig：容忍 BOM，避免 `ast.parse` 被首字符 \ufeff 打成 SyntaxError
        source = Path(module_path).read_text(encoding="utf-8-sig")
        tree = ast.parse(source)
    except (OSError, SyntaxError, UnicodeDecodeError):
        return b"<unreadable>"
    if omit_prefixes:
        def private(node):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                return node.name.startswith(omit_prefixes)
            if isinstance(node, ast.Assign):
                return all(isinstance(t, ast.Name) and t.id.startswith(omit_prefixes)
                           for t in node.targets)
            if isinstance(node, ast.AnnAssign):
                return isinstance(node.target, ast.Name) and node.target.id.startswith(omit_prefixes)
            return False

        tree.body = [node for node in tree.body if not private(node)]
    return hashlib.sha256(_canonical_ast_text(tree).encode("utf-8")).digest()


def _canonical_ast_text(node) -> str:
    """跨 Python 版本稳定的 AST 规范文本（2026-11-30 方案 A）.

    不用 `ast.dump`：其输出随解释器版本变化（3.13 起省略默认空字段），同一棵代码树在
    3.11 / 3.12 / 3.14 下会得到不同指纹。这里统一：节点类名 + 非空字段（字段值为 None 或
    空列表时省略；`Constant` 字面量总是输出，含 None），字面量带类型名。金值测试
    `tests/step01_script_gen/test_rule_fingerprint_canonical.py` 锁定跨版本一致的结果。
    """
    import ast

    if isinstance(node, ast.Constant):
        # 字面量必须总是输出（包括 None）：通用的“跳过 None 字段”会把 `Constant(None)` 抹成 `(Constant)`
        return f"Constant:{type(node.value).__name__}:{node.value!r}"
    if isinstance(node, ast.AST):
        parts = [type(node).__name__]
        for field in node._fields:
            value = getattr(node, field, None)
            if value is None or value == []:
                continue
            parts.append(f"{field}={_canonical_ast_text(value)}")
        return "(" + ",".join(parts) + ")"
    if isinstance(node, list):
        return "[" + ",".join(_canonical_ast_text(x) for x in node) + "]"
    return f"{type(node).__name__}:{node!r}"


def _module_symbol_digest(module_path, names) -> bytes:
    """按**符号闭包**摘要一个模块：只哈希指定顶层定义/赋值及其引用到的同模块符号.

    用 AST 而非 import：导入 `shared/vimax_bridge.py` 会拉起整条生图依赖链，
    且其模块级副作用与"算指纹"无关。闭包沿 `ast.Name` 引用扩展到同模块的
    函数/类/赋值；找不到的名字写入 `missing:` 标记（删除即变更）。
    """
    import ast
    import hashlib
    from pathlib import Path

    try:
        source = Path(module_path).read_text(encoding="utf-8")
        tree = ast.parse(source)
    except (OSError, SyntaxError):
        return b"<unreadable:" + str(module_path).encode("utf-8") + b">"

    defs: dict = {}
    for node in tree.body:
        name = getattr(node, "name", None)
        if isinstance(name, str):
            defs.setdefault(name, node)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    defs.setdefault(target.id, node)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            defs.setdefault(node.target.id, node)

    selected: set = set()
    stack = [name for name in names if name in defs]
    while stack:
        name = stack.pop()
        if name in selected:
            continue
        selected.add(name)
        for sub in ast.walk(defs[name]):
            if isinstance(sub, ast.Name) and sub.id in defs and sub.id not in selected:
                stack.append(sub.id)

    out = hashlib.sha256()
    for name in sorted(selected):
        out.update(name.encode("utf-8"))
        out.update((ast.get_source_segment(source, defs[name]) or "").encode("utf-8"))
    for name in sorted(set(names) - selected):
        out.update(("missing:" + name).encode("utf-8"))
    return out.digest()


def _compute_prompt_source_fingerprint() -> str:
    """**生成/修复提示词版本**指纹（诊断字段，**不参与门禁、不参与复用判定**）.

    覆盖「稿子怎么生成、被点名后怎么改」的那几处：`prompts.py` / `prompts/`
    （system prompt 与各站点模板）、`outline.py`（大纲与时长预算）、`main.py`
    （修复 prompt 与接受判据就写在这里面）。

    刻意**不**并入 `RULE_SOURCE_FINGERPRINT`：改这些只改变稿件内容，而内容变化
    已经由 `script_revision` 覆盖——把整个 `main.py` 加进判定指纹只会让门禁在
    「旧报告其实仍然有效」时无谓失效（审核 P2-5 的边界）。它只被记录：
    `step01_audit.json` 元数据 + `step01_commit.json` + 每轮审计台账。
    """
    import hashlib
    from pathlib import Path

    root = Path(__file__).resolve().parent
    files = [root / "prompts.py", root / "outline.py", root / "main.py"]
    # 2026-11-19 S04：main.py 的修复提示词与接受判据已拆到 orchestrator/，一并覆盖
    _orch_dir = root / "orchestrator"
    if _orch_dir.is_dir():
        files.extend(p for p in sorted(_orch_dir.glob("*.py")) if p.is_file())
    _prompt_dir = root / "prompts"
    if _prompt_dir.is_dir():
        files.extend(p for p in sorted(_prompt_dir.rglob("*")) if p.is_file())
    digest = hashlib.sha256()
    for path in files:
        try:
            digest.update(path.read_bytes())
        except OSError:
            continue
    return digest.hexdigest()[:16]


RULE_SOURCE_FINGERPRINT = _compute_rule_source_fingerprint()
DIRECTOR_RULE_SOURCE_FINGERPRINT = _compute_rule_source_fingerprint(director=True)


def rule_source_fingerprint_for(script: dict) -> str:
    from step01_script_gen.director_projection import is_director_projection

    return DIRECTOR_RULE_SOURCE_FINGERPRINT if is_director_projection(script) else RULE_SOURCE_FINGERPRINT
PROMPT_SOURCE_FINGERPRINT = _compute_prompt_source_fingerprint()


@dataclass
class Issue:
    code: str
    severity: str  # hard | visual_risk | advisory | video_advisory | unverified
    message: str
    shot_id: object = None
    frame_id: str = ""
    entity_id: str = ""
    field_path: str = ""
    evidence: str = ""
    related_shot_ids: list = field(default_factory=list)
    # v6.119（方案 A 其二，2026-09-25 用户决定）：审计给出的**成对修复目标**
    # `[{shot_id, field_path}]`——「哪个镜头改哪个字段」。
    # `shot_id`/`field_path` 仍是**问题定位**（问题出现在哪）；只有这里的成对条目
    # 用于**授权**。两条平行数组（field_paths + related_shot_ids）会形成过宽的
    # 笛卡尔积授权，故不采用。
    #
    # **三态**（缺一不可，混成 `[]` 会让「模型明确说不修」被当成「旧条目没提供」
    # 而回退到定位字段推导 —— v6.119 审核实测）：
    #   - `None` ：**未提供**（旧审计产物 / 旧 payload）→ 走兼容路径（原 `code`/
    #              `field_path` 推导）；
    #   - `[]`   ：**显式**「这条问题没有明确修复目标」→ **不授权**（也不给结构码
    #              的 KF 列表能力），该目标本轮不进定向修复；
    #   - 非空   ：成对模式，**只有**这些 (镜头, 字段) 进授权面。
    repair_targets: "list | None" = None
    repairable: bool = False
    closure_condition: str | dict = ""
    repair_group: dict = field(default_factory=dict)
    source_revision: str = ""

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
            "shot_id": self.shot_id,
            "frame_id": self.frame_id,
            "entity_id": self.entity_id,
            "field_path": self.field_path,
            "evidence": self.evidence,
            "related_shot_ids": self.related_shot_ids,
            "repair_targets": self.repair_targets,
            "repairable": self.repairable,
            **({"closure_condition": self.closure_condition} if self.closure_condition else {}),
            **({"repair_group": self.repair_group} if self.repair_group else {}),
            **({"source_revision": self.source_revision} if self.source_revision else {}),
        }


def parse_shot_ref(message: str):
    """Extract (shot_id, related_ids) from checklist messages.

    Supports integers, half-integer split shots (13.5), hooks, and cross-shot
    messages such as 镜头13→14.  Structured callers should prefer Issue.shot_id,
    but legacy checklist text must still never collapse 13.5 into 13.
    """
    text = str(message or "")
    if "钩子镜头" in text or "镜头hook" in text or "钩子" in text or re.match(r"^hook(?:\s|:|：)", text, re.IGNORECASE):
        return 0, []
    m = re.search(r"(?:镜头|\bshot)\s*(\d+(?:\.\d+)?)\s*(?:→|->)\s*(?:镜头|shot)?\s*(\d+(?:\.\d+)?)", text, re.IGNORECASE)
    if m:
        return m.group(1), [m.group(2)]
    m = re.search(r"(?:镜头|\bshot)\s*(\d+(?:\.\d+)?)", text, re.IGNORECASE)
    if m:
        return m.group(1), []
    return None, []


def _frame_texts(shot: dict) -> list[tuple[str, str]]:
    out = [("ff", str(shot.get("ff_desc") or ""))]
    kfs = shot.get("keyframes") or []
    for i, kf in enumerate(kfs):
        if isinstance(kf, dict):
            out.append((f"kf{i}", str(kf.get("desc") or "")))
    out.append(("lf", str(shot.get("lf_desc") or "")))
    return out


def _clauses(text: str) -> list[str]:
    return [c.strip() for c in re.split(r"[，。；！？]", text or "") if c.strip()]


def _desc_field_path(frame_id: str) -> str:
    """该帧对应的**描述字段真实路径**（`ff_desc` / `lf_desc` / `keyframes.N.desc`）.

    2026-12-05（S07）：`surface_conflict` / `weapon_state_conflict` 此前把
    `"ff_desc/lf_desc"` 当 `field_path` 写进 Issue——它不是 schema 路径，
    `validate_repair_targets` 必判死路径 ⇒ 这两条问题拿不到修复授权。
    """
    fid = str(frame_id or "")
    if fid == "ff":
        return "ff_desc"
    if fid == "lf":
        return "lf_desc"
    if fid.startswith("kf"):
        try:
            return "keyframes.%d.desc" % int(fid[2:])
        except ValueError:
            return ""
    return ""


def _layout_leaf_path(frame_id: str, leaf: str) -> str:
    """该帧布局条目的**精确叶子路径**（含 `.*.` / `kfs.*.*.` 下标）.

    `quality_issues` 与 `cross_field_checks` 是反向 import（后者取本模块的
    `Issue`），所以只能在函数内取单一实现 `cross_field_checks._layout_field_path`，
    不在这里另抄一份帧→路径规则。
    """
    from step01_script_gen.cross_field_checks import _layout_field_path
    return _layout_field_path(frame_id, leaf)


def _char_names(shot: dict) -> list[str]:
    names: list[str] = []
    for layout_key in ("frame_layouts", "char_layout"):
        layout = shot.get(layout_key)
        if isinstance(layout, dict):
            buckets = []
            for key in ("ff", "lf"):
                buckets.extend(layout.get(key) or [])
            layout = buckets
        if isinstance(layout, list):
            for item in layout:
                if not isinstance(item, dict):
                    continue
                n = str(item.get("name") or "").strip()
                if n and n not in names:
                    names.append(n)
    return names


def _eye_conflicts(shot: dict, shot_id) -> list[Issue]:
    issues: list[Issue] = []
    open_words = ("双目圆睁", "双眼圆睁", "圆睁", "睁眼", "双目大睁", "双眼大睁")
    closed_words = ("双目紧闭", "双眼紧闭", "闭眼")
    names = _char_names(shot)
    for field_name in ("prompt", "ff_desc", "lf_desc", "motion_desc"):
        text = str(shot.get(field_name) or "")
        if not text:
            continue
        # Subject inheritance works within a sentence, not across sentences.
        for sentence in re.split(r"[。；！？]", text):
            current_names: list[str] = []
            states: dict[str, set[str]] = {}
            has_explicit_time = bool(_ms.TIME_MENTION_RE.search(sentence))
            for clause in _clauses(sentence):
                if has_explicit_time:
                    states = {}
                mentioned = [n for n in names if n in clause]
                if mentioned:
                    current_names = mentioned
                has_open = any(w in clause for w in open_words)
                has_closed = any(w in clause for w in closed_words)
                if not (has_open or has_closed):
                    continue
                if len(current_names) == 1:
                    ent = current_names[0]
                    bucket = states.setdefault(ent, set())
                    if has_open:
                        bucket.add("open")
                    if has_closed:
                        bucket.add("closed")
                    if {"open", "closed"} <= bucket:
                        issues.append(Issue(
                            code="eye_state_conflict", severity="visual_risk",
                            message=f"角色{ent}同段同时出现睁眼/闭眼",
                            shot_id=shot_id, entity_id=ent, field_path=field_name,
                            evidence=sentence, repairable=True,
                        ))
                        states[ent] = set()
                elif has_open and has_closed:
                    issues.append(Issue(
                        code="eye_state_conflict_unverified", severity="unverified",
                        message="同句出现睁眼/闭眼但无法确认主语",
                        shot_id=shot_id, field_path=field_name, evidence=clause,
                        repairable=False,
                    ))
    return issues


def _action_time_issues(shot: dict, shot_id) -> list[Issue]:
    try:
        duration = float(shot.get("duration_sec") or shot.get("duration") or 0)
    except (TypeError, ValueError):
        return []
    motion = str(shot.get("motion_desc") or "")
    if duration <= 0 or not motion:
        return []
    # v6.76：与 motion_time_bounds 合并到 shared.motion_segments.max_mentioned_second
    _max_sec = _ms.max_mentioned_second(motion)
    ends = [] if _max_sec is None else [_max_sec]
    if ends and max(ends) > duration + 0.01:
        return [Issue(
            code="action_time_out_of_range", severity="visual_risk",
            message=f"动作分段到第{max(ends):g}秒，超过镜头时长{duration:g}秒",
            shot_id=shot_id, field_path="motion_desc", evidence=motion,
            repairable=True,
        )]
    return []


#: `shared.motion_segments.HeadLabel.error` 里**属于本判据**的四类。
#: `out_of_range`（整段落在镜长之外）由 `action_time_out_of_range` 负责，不在此重复；
#: 部分越界是既有 clamp 语义（不算错）。
_MOTION_LABEL_ERROR_REASONS = {
    "reversed": "区间倒置（起点晚于终点；写入侧 `atom_range` 会静默交换成顺序区间）",
    "zero_length": "零长度区间（起止相等，不是时段；`parse_segments` 会静默丢弃该段）",
    "negative": "负时间值（`parse_segments` 会静默丢弃该段）",
    "unparseable": "时间标签残片（形状像标签但按唯一时间语法解析不出来，会被静默丢弃）",
}


def _motion_time_label_issues(shot: dict, shot_id) -> list[Issue]:
    """`motion_desc` 时间标签倒置 / 零长度 / 负值 / 不可解析 → visual_risk（只报不改）.

    判据单源在 `shared.motion_segments.head_label()`（段首锚定、与写入侧共用同一套
    `TIME_SEG_RE`），但生产路径此前**零消费**：四类失败都被下游静默处理——

    - `reversed`（`4-2秒`）：`atom_range()` 静默交换成 `2-4`，事件表/时长与模型的
      原始写法分叉，而稿件文本永远保留倒置写法；
    - `zero_length`（`2-2秒` / `前0秒`）/ `negative` / `unparseable`（`2秒：…` 这类
      标签形状残片）：`parse_segments()` 直接丢弃，该段动作在时序链上不存在。

    **只报告、不改写**：写入侧的 legacy 宽容（交换/丢弃）属于播放语义决策，收紧它
    不在质量门单方面做；这里只让「被静默交换/丢弃的标签」可观测、可定向修。

    **刻意不把「两个标签区间互相重叠」判成非法**：同镜并行动作（两个主体各自的
    时间窗）可以合法重叠，升级为阻断会把合法稿挡下；`overlapping_labels()` 留给
    需要人工裁决的审计层，不在此消费。
    """
    motion = str(shot.get("motion_desc") or "")
    if not motion:
        return []
    try:
        duration = float(shot.get("duration_sec") or shot.get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0.0
    issues: list[Issue] = []
    for label in (_ms.head_label(atom, duration) for atom in _ms.atoms(motion)):
        reason = _MOTION_LABEL_ERROR_REASONS.get(label.error)
        if not reason:
            continue
        shown = label.label or label.atom[:16]
        issues.append(Issue(
            code="motion_time_label_invalid", severity="visual_risk",
            message=(
                f"镜头{shot_id} 动作时间标签「{shown}」{reason}；"
                "须改成「前N秒：…；N-M秒：…；N秒后：…」的合法顺序时段"
                "（写成能被唯一时间语法解析的正向区间）"),
            shot_id=shot_id, field_path="motion_desc", evidence=label.atom[:180],
            repair_targets=[{"shot_id": str(shot_id), "field_path": "motion_desc"}],
            repairable=True))
    return issues


def _state_order_issues(shot: dict, shot_id) -> list[Issue]:
    names = _char_names(shot)
    if not names:
        return []
    gone: set[str] = set()
    for frame_id, text in _frame_texts(shot):
        for clause in _clauses(text):
            for name in names:
                if name not in clause:
                    continue
                if any(w in clause for w in ("已没入水中", "已退场", "已消失", "已离开")):
                    gone.add(name)
                    continue
                if name in gone and any(w in clause for w in ("跃出", "跃起", "冲出", "登船", "跃上", "窜出")):
                    # `frame_id`（ff/kf0/lf）不是 schema 路径，`validate_repair_targets`
                    # 必判死路径 ⇒ 这条问题拿不到修复授权（同 S07 对
                    # `surface_conflict` 的修正）。落到真实描述字段。
                    _desc_path = _desc_field_path(frame_id) or "prompt"
                    return [Issue(
                        code="state_order_replay", severity="visual_risk",
                        message=f"{name}已退场/入水后，后续帧又重复执行入场动作",
                        shot_id=shot_id, frame_id=frame_id, entity_id=name,
                        field_path=_desc_path, evidence=clause, repairable=True,
                        repair_targets=[{"shot_id": shot_id,
                                         "field_path": _desc_path}],
                    )]
    return []


# 交互宾语短语：`扶着仰卧的杨旭` / `抱着昏倒的乙` 里的躺卧词说的是**宾语**，
# 不是本角色自己的姿态。不剥掉就会把「坐/跪 + 扶着一个躺着的人」判成同帧
# 自相矛盾（2026-12-06 镜25 实测：模型为满足 `multi_person_staging` 补写
# 「坐于画右扶着仰卧的杨旭」，反手触发 `pose_conflict` → 整轮回滚 → 死锁）。
# 只剥「动词 + ≤10 字修饰 + 的 + ≤4 字宾语」，要求带「的」是为了不误伤
# 「抱着膝盖坐在床边」这类没有宾语的自身动作。
_INTERACTION_OBJECT_RE = re.compile(
    r"(?:扶着|抱着|抬着|护着|看着|盯着|按着|搀着|搂着|托着|拽着|拉着)"
    r"[^，。；！？,;]{0,10}?的[\u4e00-\u9fff]{1,4}"
)


def _strip_interaction_objects(pose: str) -> str:
    """剥掉指向他人状态的交互宾语，只留本角色自己的姿态词."""
    return _INTERACTION_OBJECT_RE.sub("", pose or "")


def _pose_conflicts(shot: dict, shot_id) -> list[Issue]:
    issues: list[Issue] = []
    layouts = shot.get("frame_layouts") or {}
    if not isinstance(layouts, dict):
        return issues
    sitting = ("坐", "跪", "盘膝", "踞蹲", "蹲")
    # 单字「倒」会误伤「倒酒 / 倾倒 / 倒退」，只认明确的倒卧词。
    lying = ("仰卧", "躺", "卧", "倒地", "倒卧", "昏倒", "跌倒", "栽倒", "歪倒", "卧倒")
    buckets: list[tuple[str, list]] = []
    for key in ("ff", "lf"):
        if isinstance(layouts.get(key), list):
            buckets.append((key, layouts.get(key)))
    kfs = layouts.get("kfs")
    if isinstance(kfs, list):
        for i, frame in enumerate(kfs):
            if isinstance(frame, list):
                buckets.append((f"kf{i}", frame))
    for frame_id, frames in buckets:
        for item in frames:
            if not isinstance(item, dict):
                continue
            raw_pose = str(item.get("pose") or "")
            pose = _strip_interaction_objects(raw_pose)
            if any(x in pose for x in sitting) and any(l in pose for l in lying):
                # `frame_layouts.ff.pose` 缺列表下标，`validate_repair_targets` 判死路径；
                # 用唯一实现 `cross_field_checks._layout_field_path` 出 `.*.pose` /
                # `kfs.*.*.pose`，并配成对目标。
                _pose_path = _layout_leaf_path(frame_id, "pose")
                issues.append(Issue(
                    code="pose_conflict", severity="visual_risk",
                    message=f"{item.get('name','角色')}同帧姿态同时包含坐/跪和躺卧",
                    shot_id=shot_id, frame_id=frame_id,
                    entity_id=str(item.get("name") or ""), field_path=_pose_path,
                    evidence=raw_pose, repairable=True,
                    repair_targets=[{"shot_id": shot_id, "field_path": _pose_path}],
                ))
    return issues


def _surface_conflicts(shot: dict, shot_id) -> list[Issue]:
    # Only clearly incompatible carrier pairs.  “船头/船板” may describe the
    # same physical surface and must not be treated as a conflict.
    incompatible = (
        ("车厢内", "院内地面"), ("车厢内", "地面"),
        ("马背", "院内地面"), ("轿内", "院内地面"),
        ("船板", "院内地面"), ("船头", "院内地面"), ("船尾", "院内地面"),
    )
    names = _char_names(shot)
    issues: list[Issue] = []
    for frame_id, text in _frame_texts(shot):
        for clause in _clauses(text):
            found_pair = None
            for a, b in incompatible:
                if a in clause and b in clause:
                    found_pair = (a, b)
                    break
            if not found_pair:
                continue
            mentioned = [n for n in names if n in clause]
            if len(mentioned) == 1:
                _desc_path = _desc_field_path(frame_id) or "prompt"
                issues.append(Issue(
                    code="surface_conflict", severity="visual_risk",
                    message=f"{mentioned[0]}同帧出现互斥承载面: {list(found_pair)}",
                    shot_id=shot_id, frame_id=frame_id, entity_id=mentioned[0],
                    field_path=_desc_path, evidence=clause, repairable=True,
                    repair_targets=[{"shot_id": shot_id,
                                     "field_path": _desc_path}],
                ))
    return issues


def _onscreen_prop_issues(shot: dict, shot_id) -> list[Issue]:
    layouts = shot.get("frame_layouts")
    if not isinstance(layouts, dict):
        return []
    issues: list[Issue] = []
    frame_map = dict(_frame_texts(shot))
    for frame_id, text in frame_map.items():
        frames = layouts.get(frame_id)
        if frame_id.startswith("kf"):
            try:
                frames = (layouts.get("kfs") or [])[int(frame_id[2:])]
            except Exception:
                frames = []
        for item in frames or []:
            if not isinstance(item, dict) or item.get("on_screen") is not False:
                continue
            name = str(item.get("name") or "")
            for clause in _clauses(text):
                if name in clause and any(w in clause for w in ("攻击", "持刀", "持匕首", "刺出", "劈砍")):
                    issues.append(Issue(
                        code="offscreen_character_action", severity="visual_risk",
                        message=f"{name}标记离场但同帧仍要求其执行动作",
                        shot_id=shot_id, frame_id=frame_id, entity_id=name,
                        # 2026-12-05（S07）：补 `.*.` / `kfs.*.*.` 下标——旧写法
                        # `frame_layouts.lf.on_screen` 不是该镜真实字段路径，
                        # `validate_repair_targets` 判死路径 ⇒ 本码零授权。
                        field_path=_layout_leaf_path(frame_id, "on_screen"),
                        evidence=clause,
                        repairable=True,
                    ))
        # Only explicit same-owner/same-weapon claims prove a contradiction.
        from step01_script_gen.weapon_states import explicit_weapon_conflicts
        for owner, weapon in explicit_weapon_conflicts(text, _char_names(shot)):
            _desc_path = _desc_field_path(frame_id) or "prompt"
            issues.append(Issue(
                code="weapon_state_conflict", severity="visual_risk",
                message=f"{owner} 的武器「{weapon}」同帧既明确脱手又明确持握，武器状态矛盾",
                shot_id=shot_id, frame_id=frame_id, entity_id=owner,
                field_path=_desc_path, evidence=text[-180:],
                repairable=True,
                repair_targets=[{"shot_id": shot_id, "field_path": _desc_path}],
            ))
        # Holder evidence can appear in another clause of the same frame.
        # 2026-10 裁决：持械**动作**与威胁**主体**拆两张表单判（单源 registry）。
        # 原先混写成一个元组，且身份词只有「神秘人/刺客」——「黑衣人/杀手/蒙面人」
        # 持刀的场景会被误判成「同帧没有明确持刀者」。
        from step01_script_gen.prompt_semantic.registry import (
            THREAT_VISIBILITY_KEYWORDS, WEAPON_HOLDER_VERBS,
        )
        if "刀尖" in text and not (
            any(v in text for v in WEAPON_HOLDER_VERBS)
            or any(t in text for t in THREAT_VISIBILITY_KEYWORDS)
        ):
            issues.append(Issue(
                code="weapon_holder_missing", severity="visual_risk",
                message="同帧出现刀尖但没有明确持刀者",
                shot_id=shot_id, frame_id=frame_id, field_path="prompt/ff_desc",
                evidence=text[-160:], repairable=False,
            ))
    return issues


def _kf_clean_text(text: str) -> str:
    text = str(text or "")
    text = text.split("【角色锚定】", 1)[0]
    text = re.sub(r"（本帧[^）]*）", "", text)
    text = re.sub(r"（画面延续[^）]*）", "", text)
    text = re.sub(r"画面延续[，,。；;]*保持该状态", "", text)
    return re.sub(r"[，。；！？、：:（）()【】\s]", "", text)


def _kf_similarity(a: str, b: str) -> float:
    from difflib import SequenceMatcher
    aa = _kf_clean_text(a)
    bb = _kf_clean_text(b)
    if not aa or not bb:
        return 0.0
    return SequenceMatcher(None, aa, bb).ratio()


def _pose_categories(text: str) -> set[str]:
    cats: set[str] = set()
    if any(w in text for w in ("坐", "跪", "盘膝", "踞蹲", "蹲")):
        cats.add("sit")
    if any(w in text for w in ("仰卧", "躺", "卧倒", "倒地", "倒伏", "平躺")):
        cats.add("lie")
    return cats


def _prop_release_owner_issues(shot: dict, shot_id) -> list[Issue]:
    from shared.content_safety import WEAPON_WORDS
    from step01_script_gen.weapon_states import asserted_marker

    layouts = shot.get("frame_layouts")
    if not isinstance(layouts, dict):
        return []
    names = _char_names(shot)
    release_words = ("丢", "脱手", "滑落", "掉落", "坠入", "放下", "松开")
    issues: list[Issue] = []
    for frame_id, text in _frame_texts(shot):
        frames = layouts.get(frame_id)
        if frame_id.startswith("kf"):
            try:
                frames = (layouts.get("kfs") or [])[int(frame_id[2:])]
            except Exception:
                frames = []
        for clause in _clauses(text):
            if not asserted_marker(clause, release_words):
                continue
            weapon = next((w for w in WEAPON_WORDS if w in clause), "")
            if not weapon:
                continue
            if any(name in clause for name in names):
                continue
            owners = []
            for item in frames or []:
                if not isinstance(item, dict):
                    continue
                props = item.get("props") or []
                if any(weapon in str(p) or str(p) in weapon for p in props):
                    owner = str(item.get("name") or "").strip()
                    if owner and owner not in owners:
                        owners.append(owner)
            if len(owners) > 1:
                issues.append(Issue(
                    code="prop_release_owner_ambiguous", severity="visual_risk",
                    message=f"{'、'.join(owners)} 同持「{weapon}」，但“{clause}”未说明释放者，不能猜测归属",
                    shot_id=shot_id, frame_id=frame_id,
                    field_path=f"frame_layouts.{frame_id}.props",
                    evidence=clause, repairable=False,
                ))
    return issues


def _time_field_audit_issues(script: dict) -> list[Issue]:
    """阶段屏障上报的**审计段越权写入** → blocking（v6.83，二次审核发现 1）.

    `shared/semantic_barrier.TimeFieldWriteTracker` 在落盘前的 final pass 上实测
    一遍「审计段（`kf_time_window_alignment` 起）是否还有约束写时间字段」。
    第一版把结果只写日志——发现 1 指出那是 fail-open：越权写入照样重建 timeline、
    算 revision、落盘，正式结果里看不出任何异常。这里把它接进质量门，**任何
    审计段写入都是 blocking**，正式落盘状态不可能是 PASS。

    记录由 `main.py::finalize_step01_script` 写入 `script["_time_field_write_audit"]`
    （下划线键，不入盘；只在同一次运行的 gate 收集期可见）。
    """
    audit = script.get("_time_field_write_audit")
    if not isinstance(audit, dict):
        return []
    out: list[Issue] = []
    for rec in audit.get("unauthorized") or []:
        if not isinstance(rec, dict):
            continue
        name = str(rec.get("constraint") or "?")
        diff = rec.get("diff") or []
        first = str(diff[0]) if diff else ""
        out.append(Issue(
            "time_field_audit_write", "hard",
            f"审计段约束 {name} 写了时间字段（{len(diff)} 处）：{first}"
            " —— 链前 KF/时长检查的结论对最终对象不成立；"
            "该写入必须降为只报告或前移到 KF 生成之前",
            shot_id=_audit_shot_id(first),
            field_path="duration_sec",
            evidence="; ".join(str(d) for d in diff[:3]),
            repairable=False,
        ))
    return out


def _semantic_audit_shot_id(diff_line: str):
    """从 `镜头#3 语义变化` 取出 shot id（列表位置 +1，仅用于可读性）."""
    m = re.search(r"镜头#(\d+)", str(diff_line or ""))
    return m.group(1) if m else None


# ---------------------------------------------------------------------------
# v6.101（2026-09-23）：**开篇空镜过多的单一检测源**
#
# 背景：两个空镜约束 v6.99 起改为 report-only（用户决定 B：不删镜头），删除诉求
# 交结构 regen。但「交结构 regen」当时没有落地——收敛轮的目标集合只看
# `_shot_duration_issues`，看不见空镜问题。这里提供**唯一一份**检测实现：
#   · `opening_empty_shot_issues()` → 结构化 issue（供 `_structural_shot_issues` 消费）
#   · `is_opening_empty_shot()`     → 谓词（供 `opening_empty_shot_cap` 约束复用）
# 两处消费同一实现，避免「同一规则两份启发式」再次漂移。
#
# 严重度取 **advisory**：它是**节奏**问题，不是硬正确性问题——接进收敛轮是为了
# 给它一条修复路径，不是为了让门禁再多拦一类。要改成阻塞只需把 severity 换成
# `visual_risk`（一行）。
# ---------------------------------------------------------------------------
_OPENING_EMPTY_WINDOW = 3      # 只看前 N 镜
_OPENING_EMPTY_MAX = 1         # 前 N 镜最多允许几个空镜

# 空镜关键词（`opening_empty_shot_cap` 与本节共用这一份——2026-12-05 起
# `opening_empty_shot_insert` / `_remove` 已退场，词表不再有第二个副本）
_OPENING_EMPTY_HINTS = ("空镜", "环境", "远景", "水波", "树影")
# 核心事件词——含这些的镜头即使 main_subject 像空镜也不算
_OPENING_EVENT_HINTS = (
    "刺杀", "打斗", "跃出", "破水", "冲入", "现身", "遇刺", "倒地",
    "对峙", "质问", "怒喝", "惊叫", "揭露", "反转", "逼近",
)


def is_opening_empty_shot(shot) -> bool:
    """是否空镜/环境镜（**唯一实现**，`opening_empty_shot_cap` 也用它）."""
    if not isinstance(shot, dict):
        return False
    ms = str(shot.get("main_subject") or "")
    prompt = str(shot.get("prompt") or "")
    ff = str(shot.get("ff_desc") or "")
    lf = str(shot.get("lf_desc") or "")
    all_text = ms + prompt + ff + lf

    # 有台词 → 不是空镜
    if str(shot.get("narration_segment") or "").strip():
        return False
    if str(shot.get("subtitle") or "").strip():
        return False
    # 含核心事件词 → 不是空镜
    if any(h in all_text for h in _OPENING_EVENT_HINTS):
        return False
    # main_subject 含空镜关键词 → 算空镜
    if any(h in ms for h in _OPENING_EMPTY_HINTS):
        return True
    if "环境空镜" in ff or "无人" in ff or "空无一人" in ff:
        return True
    return False


def opening_empty_shot_issues(script: dict) -> list[Issue]:
    """前 N 镜空镜超上限 → advisory issue（交结构 regen 重做建立镜）."""
    shots = [s for s in (script.get("shots") or []) if isinstance(s, dict)]
    if len(shots) < _OPENING_EMPTY_WINDOW:
        return []
    window = shots[:_OPENING_EMPTY_WINDOW]
    empty_idx = [i for i, sh in enumerate(window) if is_opening_empty_shot(sh)]
    if len(empty_idx) <= _OPENING_EMPTY_MAX:
        return []
    _names = ["镜头%s(%s)" % (window[i].get("index", i + 1),
                              str(window[i].get("main_subject") or "")[:16])
              for i in empty_idx]
    return [Issue(
        code="opening_empty_shot_overload", severity="advisory",
        message=("开篇前 %d 镜有 %d 个空镜（上限 %d）：%s —— 抖音黄金 3 秒必须有主体"
                 "入场；请**重做这几镜**（合并或替换成带主体的建立镜），"
                 "代码不再自动删镜头（v6.99 report-only）"
                 % (_OPENING_EMPTY_WINDOW, len(empty_idx), _OPENING_EMPTY_MAX,
                    "、".join(_names))),
        shot_id=window[empty_idx[0]].get("index", empty_idx[0] + 1),
        field_path="main_subject",
        evidence="; ".join(_names),
        repairable=True,
    )]


def _semantic_write_audit_issues(script: dict) -> list[Issue]:
    """阶段屏障上报的**语义/结构**写入 → blocking / advisory（v6.98，审核 P0-3）.

    屏障此前只快照**时间字段**，于是审计段里「`del shots[ri]`」这类语义级写入
    完全不可见：审核实测 `opening_empty_shot_remove` 在审计边界之后 `shots.pop(0)`，
    删掉的是完整镜头对象（prompt / ff / lf / motion / KF / 布局 / 姿态 / 道具），
    而屏障零报告——「审计段只读」这条契约只在注释里成立。

    两类落盘（由 `main.py::_record_semantic_write_audit` 写入 `_semantic_write_audit`）：

      - `unauthorized` → **blocking**：审计段里**未受豁免的结构写入**——
        **镜头数变化 / 对象增删替换（含等数量替换）/ 纯重排 / hook 有无 /
        角色 identifier 集合变化**。**逐镜语义字段的改写不在其列**：审计段之后的
        71 个硬修复约束本来就是靠写 `prompt`/`ff_desc`/`lf_desc` 工作的，
        把它们判越权会让每次运行必然 BLOCK（见 v6.98/v6.99 的两次收窄记录）。
      - `sanctioned` → **advisory 留证**：`STRUCTURAL_SANCTIONED_WRITERS` 里的约束。
        **v6.99 起该白名单为空集**（开篇空镜删除已改为 report-only），保留这条分支
        是为了让「审计段允许哪些结构写入者」继续是一个可审查的显式声明。
    """
    audit = script.get("_semantic_write_audit")
    if not isinstance(audit, dict):
        return []
    out: list[Issue] = []
    for rec in audit.get("unauthorized") or []:
        if not isinstance(rec, dict):
            continue
        name = str(rec.get("constraint") or "?")
        diff = rec.get("diff") or []
        first = str(diff[0]) if diff else ""
        out.append(Issue(
            "semantic_audit_write", "hard",
            f"审计段约束 {name} 改动了语义/结构（{len(diff)} 处）：{first}"
            " —— 审计段必须只读；镜头增删/重排/语义改写会让链前结论对最终对象不成立；"
            "该写入必须降为只报告，或登记进 STRUCTURAL_SANCTIONED_WRITERS 并给出理由",
            shot_id=_semantic_audit_shot_id(first),
            field_path="shots",
            evidence="; ".join(str(d) for d in diff[:3]),
            repairable=False,
        ))
    for rec in audit.get("sanctioned") or []:
        if not isinstance(rec, dict):
            continue
        name = str(rec.get("constraint") or "?")
        diff = rec.get("diff") or []
        first = str(diff[0]) if diff else ""
        out.append(Issue(
            "structural_write_sanctioned", "advisory",
            f"审计段受豁免的结构写入 {name}（{len(diff)} 处）：{first}"
            " —— 产品行为（开篇空镜合并），默认不阻塞；被删镜的 KF/环境多样性随 del 丢失",
            shot_id=_semantic_audit_shot_id(first),
            field_path="shots",
            evidence="; ".join(str(d) for d in diff[:3]),
            repairable=False,
        ))
    return out


def _audit_shot_id(diff_line: str):
    """从 `shot 3.duration_sec: 4 -> 8` 取出 shot id；取不到就返回 None."""
    m = re.search(r"index=([^)]+)\)", str(diff_line or ""))
    if m:
        return m.group(1)
    m = re.match(r"shot\s+(\S+?)\.", str(diff_line or ""))
    return m.group(1) if m else None


def final_time_invariant_issues(script: dict) -> list[Issue]:
    """**最终时间不变量**（v6.83，二次审核发现 1 实施 #4）.

    必须在**最后一个**时间写入者之后运行——即 `finalize_step01_script()` 里
    hard-fix 与 timeline 序列化都跑完之后。三条判据针对的是同一个失效模式：
    某个写入者在 KF 时间检查之后改了时长，于是链前的「KF 落在镜内」结论对最终
    对象不再成立。

      - 每个 KF `0 < t_sec <= duration_sec` → `hard`
      - `duration == duration_sec`（同值口径）→ `hard`
      - `duration == timecode.end - timecode.start`（时间轴自洽）→ `hard`

    与 `_keyframe_timeline_issues` 的分工：那里查帧**之间**的关系（递增/过近/
    重复），这里查帧与**镜头时长的边界**关系——两者此前都没有覆盖
    `t_sec > duration_sec`，所以 12s 夹成 8s 后 `t_sec=10` 的帧可以静默落盘。
    """
    from shared.kf_time import get_kf_t_sec

    out: list[Issue] = []
    units: list[tuple[object, dict]] = []
    if isinstance(script.get("hook"), dict):
        units.append(("hook", script["hook"]))
    units += [(s.get("index", i + 1), s) for i, s in enumerate(script.get("shots") or [])
              if isinstance(s, dict)]

    for shot_id, shot in units:
        # v6.84（二次审核发现 5）：`duration_sec` 缺失时**回退 `duration`**。
        # 原实现只读 `duration_sec`，而钩子/新生成镜头按 schema 只保证 `duration`
        # ——于是钩子质量门（跑在时间派生之前）里 dur=0，整个 KF 检查被
        # `if dur <= 0: continue` 跳过，`t_sec=0` 一路漏到落盘前才暴露。
        try:
            dur = float(shot.get("duration_sec") or shot.get("duration") or 0)
        except (TypeError, ValueError):
            dur = 0.0
        raw_d = shot.get("duration")
        if raw_d is not None:
            try:
                if abs(float(raw_d) - dur) > 0.011:
                    out.append(Issue(
                        "duration_two_calibers", "hard",
                        f"duration({raw_d}) 与 duration_sec({shot.get('duration_sec')}) 不一致"
                        " —— 时长的唯一口径是 duration_sec 派生出的同值",
                        shot_id=shot_id, field_path="duration_sec",
                        evidence=f"{raw_d} vs {shot.get('duration_sec')}",
                        repairable=False,
                    ))
            except (TypeError, ValueError):
                pass
        tc = shot.get("timecode")
        if isinstance(tc, dict):
            try:
                span = float(tc.get("end")) - float(tc.get("start"))
            except (TypeError, ValueError):
                span = None
            if span is not None and abs(span - dur) > 0.011:
                out.append(Issue(
                    "timecode_span_mismatch", "hard",
                    f"timecode 跨度 {span:.2f}s ≠ duration_sec {dur:.2f}s",
                    shot_id=shot_id, field_path="duration_sec",
                    evidence=f"span={span:.3f} dur={dur:.3f}",
                    repairable=False,
                ))
        if dur <= 0:
            continue
        for j, kf in enumerate(shot.get("keyframes") or []):
            if not isinstance(kf, dict):
                continue
            t = get_kf_t_sec(kf, shot)
            if t is None:
                continue
            if t <= 0:
                # v6.84（发现 5）：`t_sec<=0` 是**首帧重复**问题（首帧与镜头起点
                # 重合，等于让图片模型连画两帧同一时刻），不是「时长被链后写坏」。
                # 单独编码，避免误导定位。
                out.append(Issue(
                    "kf_at_shot_start", "hard",
                    f"第{j}个关键帧 t_sec={t:.3f}s 落在镜头起点（契约要求 "
                    f"0 < t_sec <= duration_sec）——首帧与开场态重复",
                    shot_id=shot_id, frame_id=f"kf{j}", field_path="keyframes.t_sec",
                    evidence=f"t_sec={t:.3f} duration_sec={dur:.3f}",
                    repairable=False,
                ))
            elif t > dur + 0.01:
                out.append(Issue(
                    "kf_time_out_of_shot", "hard",
                    f"第{j}个关键帧 t_sec={t:.3f}s 越出镜长 {dur:.2f}s"
                    " —— 时长在 KF 检查之后被改过（链后写入），该帧不可能被拍到",
                    shot_id=shot_id, frame_id=f"kf{j}", field_path="keyframes.t_sec",
                    evidence=f"t_sec={t:.3f} duration_sec={dur:.3f}",
                    repairable=False,
                ))
    return out


def _kf_segment_missing_issues(shot: dict, shot_id) -> list[Issue]:
    """缺段检测：某明确动作时段没有任何帧归属它 → 结构化 blocking.

    v6.143（2026-09-27 用户裁决）：判据来自唯一事实源 `kf_coverage.analyze`
    ——「一帧只归属一个明确事件」，边界帧不再同时充当相邻两段的证据。
    CLAUDE.md v6.33 的「kf 个数 ≥ 时段数」此前只在约束层（HARD、无消费者）
    与校验层（warning-only）报，质量门不收，于是「约束报缺帧 + 质量门 PASS」
    并存。这里只接入**已核实**的那一类；其它约束 HARD 不顺带升级。

    **零帧也要报**：显式分 N 段却一帧都没有是最严重的一类，故本函数在
    `_keyframe_timeline_issues` 的「无帧早退」**之前**调用。
    """
    # v6.143（2026-09-27 用户裁决）：**缺段**接入结构化质量门。
    #
    # 判据来自唯一事实源 `kf_coverage.analyze`——「一帧只归属一个明确事件」，
    # 边界帧不再同时充当相邻两段的证据。CLAUDE.md v6.33 的「kf 个数 ≥ 时段数」
    # 此前只在约束层（HARD、无消费者）与校验层（warning-only）报，质量门不收，
    # 于是「约束报缺帧 + 质量门 PASS」并存。这里只接入**已核实**的那一类：
    # 某明确动作时段没有任何帧归属它。其它约束 HARD 不顺带升级。
    # 某明确动作时段没有任何帧归属它
    issues: list[Issue] = []
    motion = str(shot.get("motion_desc") or "").strip()
    if motion:
        from step01_script_gen.kf_coverage import analyze as _analyze_kf_cov2
        _cov2 = _analyze_kf_cov2(shot)
        for _si in _cov2.missing:
            _a, _b, _body = _cov2.segments[_si]
            issues.append(Issue(
                code="kf_segment_missing", severity="visual_risk",
                message=(
                    f"motion 时段 {_a:g}-{_b:g}s「{str(_body)[:40]}」没有**按时间"
                    f"归属**它的关键帧（本镜 {len(_cov2.slots)} 帧 / "
                    f"{len(_cov2.required)} 个需要独立帧的时段）。"
                    f"**必须动作**（①或②，也可并用；验收口径是**每个需帧时段都有"
                    f"一帧、且该帧文案描写的是它自己那段**）："
                    f"① 在 keyframes **新增 1 帧**（t_sec 取 {(_a + _b) / 2:g}，"
                    f"即该段中点；time_ratio = 段中点 / duration_sec），desc 描写"
                    f"**该段动作**，并在 frame_layouts.kfs **按同序号追加等长条目**"
                    f"（两表长度必须始终相等）；"
                    f"② 若已有帧与相邻段**时间/内容错位**（帧文案写的是别段事件，"
                    f"或它正落在两段交界），**允许一并调整**该帧的 t_sec、desc 与"
                    f"对应的 frame_layouts.kfs 条目——但**只搬 t_sec 不改文案**、"
                    f"或只补不调，都会把同一条缺陷挪到相邻段（实测：1-2s 的"
                    f"「反手一掌」被画在 2.5s、文案写「掌风扫向」）。"
                    f"**裁决口径**：只要满足「每个需帧时段都有一帧、且该帧文案"
                    f"描写它自己那段」，①②怎么组合都算修好——同一帧若另有"
                    f"`kf_event_window_mismatch`（那条要求不改 t_sec），照它的"
                    f"要求**改写文案 + 为本段补帧**即可，不必搬 t_sec。"
                    f"**新增帧的 desc 怎么写**：必须**逐字嵌入**本时段的动作短语"
                    f"（「{str(_body)[:24]}」这类原词要出现），并且**不要复述别的时段**"
                    f"的动作词——新帧文案若更像相邻段，会被判 `kf_event_window_mismatch`"
                    f"（公共角色名/场景名不算动作，判据只认动作与状态的重叠）。"
                    f"**禁止**改写、删除或合并 motion_desc 来消除本条"
                    f"——那只会让告警消失，动作证据并没有增加。"
                ),
                shot_id=shot_id, frame_id=f"seg{_si}", field_path="keyframes",
                evidence=f"seg[{_si}] {_a:g}-{_b:g}s = {str(_body)[:60]}",
                repair_targets=[
                    {"shot_id": shot_id, "field_path": "keyframes"},
                    {"shot_id": shot_id, "field_path": "frame_layouts.kfs"},
                ],
                repairable=True,
            ))
    return issues


def _keyframe_timeline_issues(shot: dict, shot_id) -> list[Issue]:
    """Validate the final keyframe contract as one unit.

    Count alone is not enough: frames must be strictly ordered, no two frames
    may repeat the same event, and each frame layout must describe the same
    character state as its description.
    """
    from shared.kf_time import get_kf_t_sec

    kfs = [k for k in (shot.get("keyframes") or []) if isinstance(k, dict)]
    # v6.143：缺段先判——**零帧**是最严重的缺段，不能落在早退之后
    issues: list[Issue] = _kf_segment_missing_issues(shot, shot_id)
    if not kfs:
        return issues

    timed: list[tuple[int, dict, float | None]] = []
    for i, kf in enumerate(kfs):
        timed.append((i, kf, get_kf_t_sec(kf, shot)))

    # Strict timeline; same/near-same moments are ambiguous for image/video
    # generation and must not be repaired by merely re-spreading identical text.
    prev_t: float | None = None
    prev_i = -1
    for i, _kf, t in timed:
        if t is None:
            issues.append(Issue(
                code="kf_time_missing", severity="visual_risk",
                message=f"第{i}个关键帧缺少可解析的 t_sec/time_ratio",
                shot_id=shot_id, frame_id=f"kf{i}", field_path="keyframes.t_sec",
                repairable=True,
            ))
            continue
        if prev_t is not None:
            if t <= prev_t + 1e-6:
                issues.append(Issue(
                    code="kf_time_not_strict", severity="visual_risk",
                    message=f"关键帧时间未严格递增：kf{prev_i}={prev_t:.3f}s，kf{i}={t:.3f}s",
                    shot_id=shot_id, frame_id=f"kf{prev_i}->kf{i}",
                    field_path="keyframes.t_sec", evidence=f"{prev_t:.3f} -> {t:.3f}",
                    repairable=True,
                ))
            elif t - prev_t < 0.08:
                issues.append(Issue(
                    code="kf_time_too_close", severity="visual_risk",
                    message=f"关键帧间隔过小：kf{prev_i}->kf{i} 仅 {t - prev_t:.3f}s，无法表达两个独立状态",
                    shot_id=shot_id, frame_id=f"kf{prev_i}->kf{i}",
                    field_path="keyframes.t_sec", repairable=True,
                ))
        prev_t, prev_i = t, i

    for i in range(len(timed)):
        ii, kf_i, ti = timed[i]
        for j in range(i + 1, len(timed)):
            jj, kf_j, tj = timed[j]
            if ti is None or tj is None or abs(tj - ti) > 0.30:
                continue
            similarity = _kf_similarity(
                str(kf_i.get("desc") or ""), str(kf_j.get("desc") or "")
            )
            if similarity >= 0.90:
                issues.append(Issue(
                    code="kf_event_duplicate", severity="visual_risk",
                    message=f"kf{ii} 与 kf{jj} 在 {abs(tj - ti):.3f}s 内重复表达同一事件（相似度 {similarity:.0%}）",
                    shot_id=shot_id, frame_id=f"kf{ii}->kf{jj}",
                    field_path="keyframes.desc", repairable=True,
                ))
                break

    layouts = shot.get("frame_layouts")
    layout_kfs = layouts.get("kfs") if isinstance(layouts, dict) else None
    if isinstance(layout_kfs, list) and len(layout_kfs) != len(kfs):
        issues.append(Issue(
            code="kf_layout_count_mismatch", severity="visual_risk",
            message=f"keyframes={len(kfs)} 与 frame_layouts.kfs={len(layout_kfs)} 数量不一致",
            shot_id=shot_id, field_path="frame_layouts.kfs", repairable=True,
        ))

    # Per-frame description/layout pose consistency.
    if isinstance(layout_kfs, list):
        for i, kf in enumerate(kfs):
            desc = str(kf.get("desc") or "")
            if not desc:
                continue
            frame = layout_kfs[i] if i < len(layout_kfs) and isinstance(layout_kfs[i], list) else []
            frame_names = [str(item.get("name") or "").strip() for item in frame
                           if isinstance(item, dict)]
            for item in frame:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name") or "").strip()
                if not name or name not in desc:
                    continue
                clauses = []
                for clause in re.split(r"[，。；！？、]", desc):
                    subject, span = leading_named_span(clause, frame_names)
                    if subject == name:
                        clauses.append(span)
                if not clauses:
                    continue
                if any(w in "".join(clauses) for w in ("从", "转为", "随后", "继而", "起身", "坐起", "躺下", "倒下", "翻倒")):
                    continue
                desc_cats = set().union(*(_pose_categories(c) for c in clauses))
                layout_cats = _pose_categories(str(item.get("pose") or ""))
                if ({"sit", "lie"} <= desc_cats) or (
                    "sit" in desc_cats and "lie" in layout_cats
                ) or (
                    "lie" in desc_cats and "sit" in layout_cats
                ):
                    issues.append(Issue(
                        code="kf_desc_layout_pose_conflict", severity="visual_risk",
                        message=f"{name} 的关键帧描述与 frame_layouts.kfs[{i}] 姿态互斥",
                        shot_id=shot_id, frame_id=f"kf{i}", entity_id=name,
                        field_path=f"frame_layouts.kfs[{i}].pose",
                        evidence=f"desc={desc[-120:]} layout_pose={item.get('pose')}",
                        repairable=True,
                    ))

    # Event text must match the motion segment it occupies.  This catches a
    # frame that was only moved by timestamp while its content still belongs to
    # an earlier or later event.
    motion = str(shot.get("motion_desc") or "").strip()
    if motion and len(timed) >= 2:
        # 2026-09-27：归属与错位判据改走**唯一判据** `kf_coverage.analyze`
        # ——同一函数也是 `kf_event_order` 与 `_check_kf_time_window_alignment`
        # 的判据来源，三处不再各持一套口径。阈值未动（0.45 / 0.12）。
        from step01_script_gen.kf_coverage import analyze as _analyze_kf_coverage
        try:
            scene_prefix = str(shot.get("ff_desc") or "").split("，", 1)[0].strip()
            if scene_prefix:
                scene_prefix += "，"
            _cov = _analyze_kf_coverage(shot, scene_prefix=scene_prefix)
            segs = _cov.segments
            if len(segs) >= 2:
                for _slot in _cov.slots:
                    if not _slot.mismatched:
                        continue
                    own, best = _slot.own, _slot.best
                    # v6.106（2026-09-24 第二十八次重跑实测）：原标题只说「更匹配
                    # 另一个时段」，模型连改两轮都没改对（判据是字符重叠相似度，
                    # 它不知道往哪儿写）。把**本时段该写什么**直接给出——与缺段
                    # 告警给「缺段内容」同一做法：可确定的部分算好交给模型。
                    issues.append(Issue(
                        code="kf_event_window_mismatch", severity="visual_risk",
                        message=(
                            f"kf{_slot.index} 位于 {segs[own][0]:g}-{segs[own][1]:g}s，"
                            f"但内容更匹配 {segs[best][0]:g}-{segs[best][1]:g}s 的事件。"
                            f"**必须动作**：把该帧 desc 改写成描写**本时段**"
                            f"[{segs[own][0]:g}-{segs[own][1]:g}s] 的事件"
                            f"（该时段内容：「{str(segs[own][2] if len(segs[own]) > 2 else '')[:40]}」），"
                            f"不得再描写 {segs[best][0]:g}-{segs[best][1]:g}s 的事件"
                            f"（「{str(segs[best][2] if len(segs[best]) > 2 else '')[:30]}」），"
                            f"也不得改动该帧的 t_sec。"
                        ),
                        shot_id=shot_id, frame_id=f"kf{_slot.index}",
                        field_path="keyframes.desc",
                        evidence=_slot.desc[-120:], repairable=True,
                        # 2026-11-07：改写帧文案时常要同步该帧 stage 与 kfs[i] 布局，
                        # 否则一动就撞 kf_desc_layout_pose_conflict。精确到帧下标，
                        # 且只给**确实存在**的叶子（不存在的目标会让整条 issue 被
                        # validate_repair_targets 拒成「无授权」）。
                        repair_targets=_kf_mismatch_targets(shot, shot_id, _slot.index),
                    ))
        except Exception as _degrade_exc:
            from shared.degrade import note_degraded as _note_degraded
            _note_degraded("step01_script_gen/quality_issues.py:_keyframe_timeline_issues", _degrade_exc)

    return issues


# ---------------------------------------------------------------------------
# v6.124（用户口径 (a) 窄版）：kf 描述里**明确可见**的人物缺 `frame_layouts.kfs[i]`
# 条目 → 结构化门 blocking
#
# 为什么要有它（2026-09-25 冻结稿实测）：
#   · 这类缺陷**确定性存在**——约束引擎 `frame_spec_consistency` 在冻结稿上报了
#     19 处 HARD（`[CONSTRAINT] HARD 未解决 37 处` 的一部分）；
#   · 但**质量门 blocking = 0**——`collect_structured_issues` 里没有这一类的检测器，
#     所以「把类别名加进 `_QUALITY_BLOCKING_CATEGORIES`」解决不了漏检（那只影响
#     checklist 告警的严重度分级）；
#   · 而模型审计只在部分轮次报出来（同一 revision 两次独立审计：3 vs 10 条 blocking、
#     code 无一重合）。
#   → 于是「最终 blocking 为零」推不出「没有已知 HARD 缺陷」。
#
# 为什么是**窄版**：`frame_spec_consistency._check_roster_coverage` 只要 desc 里
# 出现名字就报冲突（连「已无某人」「已走远」这类画外描述也报）。整类升级为 blocking
# 会造出大量**误拦**（用户 2026-09-25 核对）。这里只拦**能确认画面上看得见**的：
#   · 名字后紧跟可见状态/动作/体征词（`_KF_VISIBLE_MARKERS`）；
#   · 且名字附近没有画外/封闭/否定标记（`_KF_OFFSCREEN_MARKERS`）；
#   · 拿不准的（「听香在车厢内」「转向听香，盯着她」）**不拦**——只收窄召回，
#     不制造不可修的 BLOCK。
# ---------------------------------------------------------------------------
# 名字**之后**（同一分句内）出现的可见证据。刻意只收「能在画面里被看到」的词：
# 姿态/位置/外观/动作/伤情。**不含**「盯/看/望」这类注意动词——被注视的人未必入画。
_KF_VISIBLE_MARKERS = (
    # 姿态 / 位置 / 外观
    "撑伞", "静立", "站立", "站着", "起身", "跪坐", "跪", "坐", "躺", "仰卧",
    "俯身", "趴", "伏", "靠", "倚", "蹲", "披头散发", "满面", "脸色", "神情",
    # 动作（手/身体可被看到）
    "环住", "抱", "搂", "扶", "牵", "拎", "提", "握", "持", "抬", "伸", "挥",
    "按", "推", "拉", "扇", "拍", "抓", "捂", "指", "点", "摇", "跪伏",
    # 可见表情 / 发声动作
    "尖叫", "唱歌", "哭", "笑", "点头", "摇头", "瞪", "睁", "张口", "张嘴",
    # 伤情 / 体征（画面上可见）
    "心口", "胸口", "洇痕", "血痕", "血迹", "伤口", "暗红",
)
# 名字**附近**出现这些 → 不判「明确可见」（画外 / 封闭空间 / 否定 / 仅声音）
_KF_OFFSCREEN_MARKERS = (
    "已走远", "走远", "不见踪影", "没入", "入水", "沉入", "尚未现身", "未现身",
    "没有出现", "画外", "画面外", "背对", "背影", "只有声音", "传来", "声音",
    "听见", "车厢", "车内", "屋内", "屋里", "门内", "门后", "屏风后", "帐内",
    "远处", "消失", "不见", "已无", "不在了", "没有",
)


def _kf_name_clearly_visible(name: str, desc: str) -> bool:
    """`name` 在该 desc 里是否有**可确认的可见证据**（保守判据，无证据即不判）.

    **按分句判定**（v6.124 实测修正）：画外/否定标记必须与本名字在**同一分句**内
    才算数——按固定字符窗口看会把别人的状态算到这个名字头上：

        「…听香轻启朱唇唱歌，老农已走远」→ 12 字窗口里含「走远」→ 误判她画外。

    同一分句内再要求「名字**之后**」出现可见证据（`听香←撑伞/跪坐/尖叫`），
    避免把「A 盯着 B」里的 B 算成明确可见。
    """
    import re as _re

    for clause in _re.split(r"[，。；、！？：,;!?]", desc or ""):
        if name not in clause:
            continue
        if any(w in clause for w in _KF_OFFSCREEN_MARKERS):
            continue
        for m in _re.finditer(_re.escape(name), clause):
            after = clause[m.end():]
            if any(w in after for w in _KF_VISIBLE_MARKERS):
                return True
    return False


def _kf_person_visibility_issues(shot: dict, shot_id) -> list[Issue]:
    """明确可见但在该帧布局里没有条目的人物（v6.124，窄版）.

    **成对修复目标**（v6.124.1，用户 2026-09-25 核对）：本检测器自己声明精确的
    `repair_targets` = `keyframes[i].desc` + `frame_layouts.kfs[i]`，**点名到帧**。
    此前靠 `_KF_STRUCTURAL_CODES` 给「KF 列表本身」的列表级授权，会让模型连带
    获得同镜**其他帧**的 `keyframes`/`frame_layouts.kfs` 权限（用户两帧最小样例
    复现：只报 kf0 缺人，kf1 的描述与布局也可改）——超出窄检测器的本意。
    """
    from shared.frame_spec import is_on_screen

    fl = shot.get("frame_layouts")
    if not isinstance(fl, dict):
        return []
    # v6.124.1：**不得**先过滤掉非列表行再按下标取帧。`kfs` 里混进一行坏数据时，
    # 过滤会让其后的帧整体前移一位，`kfs[i]` 与 `keyframes[i]` 就此错位（漏真帧、
    # 报错帧）。按**原始下标**对齐：坏行 = 该帧没有任何有效条目，照常判缺人
    # ——坏数据不是「没问题」（准则 7），且修复目标 `frame_layouts.kfs[i]` 仍然
    # 是该镜的真实路径，能被授权改写回一个合法列表。
    kfs = fl.get("kfs")
    if not isinstance(kfs, list):
        return []
    roster = [str(e.get("name", "")).strip()
              for e in (shot.get("char_layout") or []) if isinstance(e, dict)]
    roster = [n for n in roster if n]
    if not roster or not kfs:
        return []

    issues: list[Issue] = []
    for i, kf in enumerate(shot.get("keyframes") or []):
        if not isinstance(kf, dict) or i >= len(kfs):
            continue
        desc = str(kf.get("desc") or "")
        if not desc:
            continue
        _row = kfs[i] if isinstance(kfs[i], list) else []
        present = {str(e.get("name", "")).strip() for e in _row
                   if isinstance(e, dict) and is_on_screen(e)}
        for name in roster:
            if name in present or name not in desc:
                continue
            if not _kf_name_clearly_visible(name, desc):
                continue
            issues.append(Issue(
                code="kf_person_missing_in_layout", severity="hard",
                message=(
                    f"关键帧 kf{i} 的描述明确可见「{name}」，但 "
                    f"frame_layouts.kfs[{i}] 里没有该角色条目——按布局出图会少一个人。"
                    f"修法二选一：①在 `frame_layouts.kfs[{i}]` 补该角色的条目"
                    f"（name/pose/position 等与描述一致）；②若她/他其实不在画面内，"
                    f"把 `keyframes[{i}].desc` 改成明确画外的写法。"),
                shot_id=shot_id, frame_id=f"kf{i}", entity_id=name,
                field_path=f"frame_layouts.kfs[{i}]",
                # 两种修法各自对应**本帧**的一个字段，点名到帧（不带下标 = 授权整镜
                # 同名字段，那正是要避免的越权面）
                repair_targets=[
                    {"shot_id": shot_id, "field_path": f"keyframes[{i}].desc"},
                    {"shot_id": shot_id, "field_path": f"frame_layouts.kfs[{i}]"},
                ],
                evidence=desc[:180], repairable=True,
            ))
    return issues


def _split_boundary_issues(script: dict) -> list[Issue]:
    """后镜重放了**前一镜尾帧已完成**的动作 → blocking（v6.84 起覆盖所有相邻镜对）.

    原实现只对**半整数** index 生效（`_do_pre_split_oversized_shots` 当年拆出的
    子镜）。阶段 1 的 `shot_index_renumber` 把 index 归一成连续整数之后，这条检测
    会彻底失效——而它抓的缺陷（后镜把前一镜已经演完的动作再演一遍）**与拆镜无关**，
    任何相邻镜对都可能发生。所以把范围从「拆镜对」放成「所有相邻镜对」，
    判据、阈值和状态回退守卫都不变。
    """
    from difflib import SequenceMatcher
    from step01_script_gen.state_updates import (
        extract_states, has_role_state_regression,
    )

    shots = [s for s in (script.get("shots") or []) if isinstance(s, dict)]
    issues: list[Issue] = []

    for pair_i in range(1, len(shots)):
        shot, prev = shots[pair_i], shots[pair_i - 1]
        if not isinstance(prev, dict):
            continue
        prev_lf = str(prev.get("lf_desc") or "").strip()
        motion = str(shot.get("motion_desc") or "").strip()
        if not prev_lf or not motion:
            continue
        prev_clauses = [c.strip() for c in re.split(r"[，。；、]", prev_lf) if c.strip()]
        names = _char_names(shot)

        def _intermediate_change(earlier: list[str], candidate: str) -> bool:
            previous = extract_states(prev_lf, names)
            candidate_states = extract_states(candidate, names)
            earlier_states = [extract_states(body, names) for body in earlier]
            return has_role_state_regression(earlier_states, previous, candidate_states)

        segments = [x.strip() for x in re.split(r"[;；]", motion) if x.strip()]
        earlier_bodies: list[str] = []
        for seg_i, atom in enumerate(segments):
            m = re.match(
                r"(?P<range>\d+(?:\.\d+)?\s*(?:-|~|至|到)\s*\d+(?:\.\d+)?\s*秒?)"
                r"\s*[：:]\s*(?P<body>.*)",
                atom,
            )
            body = m.group("body").strip() if m else ""
            if seg_i == 0:
                if body:
                    earlier_bodies.append(body)
                continue
            if not m or not body:
                continue
            score = max(
                (SequenceMatcher(None, body, c).ratio() for c in prev_clauses),
                default=0.0,
            )
            if score >= 0.62 and not _intermediate_change(earlier_bodies, body):
                issues.append(Issue(
                    code="split_boundary_replay", severity="visual_risk",
                    message=(f"镜头{shot.get('index')} {m.group('range')} 重复前一镜"
                             f"（镜头{prev.get('index')}）尾帧已完成的动作"
                             f"（相似度 {score:.0%}）"),
                    shot_id=shot.get("index"),
                    field_path="motion_desc",
                    evidence=body,
                    repairable=True,
                ))
                break
            earlier_bodies.append(body)
    return issues


def _timeline_issues(script: dict) -> list[Issue]:
    if not script.get("timeline"):
        return []
    try:
        from step01_script_gen.timecode import timeline_consistency_errors
        errors = timeline_consistency_errors(script)
    except Exception as exc:
        return [Issue("CHECK_FAILED", "hard", f"时间轴检查异常: {exc}", repairable=False)]
    return [Issue("timeline_consistency", "hard", err,
                  field_path="timeline", repairable=False) for err in errors]


def _kf_mismatch_targets(shot: dict, shot_id: str, index: int) -> list:
    """`kf_event_window_mismatch` 的精确修复目标（帧描述 + 该帧 stage + 对应 kfs 布局）.

    只列**镜头里真实存在**的路径：`validate_repair_targets` 对任一条无效目标会拒绝
    整条 issue（半组修复更糟），所以缺 stage / 缺布局条目时宁可不授权。
    """
    out: list = [{"shot_id": str(shot_id), "field_path": "keyframes[%d].desc" % index}]
    try:
        _kfs = shot.get("keyframes") or []
        if 0 <= index < len(_kfs) and isinstance(_kfs[index], dict) and "stage" in _kfs[index]:
            out.append({"shot_id": str(shot_id), "field_path": "keyframes[%d].stage" % index})
        _layout = (shot.get("frame_layouts") or {}).get("kfs") or []
        if 0 <= index < len(_layout):
            out.append({"shot_id": str(shot_id),
                        "field_path": "frame_layouts.kfs[%d]" % index})
    except Exception:
        pass
    return out


def _duration_budget_issues(script: dict) -> list[Issue]:
    """Make the configured legal duration range a blocking invariant.

    S34：`DURATION_TARGET_*` 只是优先规划范围，**不**在这里当硬门。合法区间由
    `DURATION_MIN_SEC`/`DURATION_MAX_SEC` 决定（旧默认 60-90，新候选 60-120）；
    超出时要求重新安排镜头/表达，而不是按比例压缩或截断声音。
    """
    shots = [s for s in (script.get("shots") or []) if isinstance(s, dict)]
    if not shots:
        return []
    from step01_script_gen.timecode import effective_duration_sec

    durations = []
    for shot in shots:
        try:
            durations.append(effective_duration_sec(shot))
        except (TypeError, ValueError):
            return []
    total = sum(durations)
    if DURATION_MIN_SEC - 0.01 <= total <= DURATION_MAX_SEC + 0.01:
        return []
    targets: list = []
    hint = ""
    if total > DURATION_MAX_SEC:
        msg = (f"正片总时长 {total:.1f}s > {DURATION_MAX_SEC:g}s，违反 "
               f"{DURATION_MIN_SEC:g}-{DURATION_MAX_SEC:g}s 验收区间；"
               "需**重新安排表达与镜头**（合并重复/无信息镜头、重排动作），"
               "不按比例压缩、不静默截断台词或动作")
        # 2026-11-07（run17 r1 实测）：这条问题唯一合法的修法是改各镜 duration，
        # 但旧 Issue 没有 repair_targets、code 也不在 _REPAIR_CODE_FIELDS 里 ⇒ 授权
        # 面为空；模型一改 duration 就被整轮判越权（rejected_by_validation）。
        # 这里按「可压缩余量」挑镜，给**精确到镜**的授权，并写明目标秒数。
        #
        # 2026-11-22（S14 M04，ch2 94.62s）：余量必须相对**可证明的内容下限**
        # （`timecode.shot_content_floor`：实际播出正文估时、闭合动作时段、关键帧时刻，
        # 与正式时间轴同一算法），不是相对固定的最小镜长——旧写法把旁白 9s、台词 7.85s
        # 的镜头授权压到 3s，正式时间轴随后又按发声撑回去（或缩放时间轴加速动作）。
        # 只分配消除超额所需的秒数；余量合计不够时**不授权缩时**，明确报告差额。
        from step01_script_gen.timecode import shot_content_floor
        try:
            _fps = float(script.get("fps", _MERGE_FPS) or _MERGE_FPS)
        except (TypeError, ValueError):
            _fps = float(_MERGE_FPS)
        _need = total - DURATION_MAX_SEC
        _eps = 1.0 / max(_fps, 1.0)
        _rows = []
        for _s, _d in zip(shots, durations):
            _floor = float(shot_content_floor(_s, _fps))
            _rows.append((max(0.0, _d - _floor), str(_s.get("index")), _d, _floor))
        _room_total = sum(_r[0] for _r in _rows if _r[0] > _eps)
        if _room_total + 0.01 >= _need:
            _left, _hints = _need, []
            for _room, _sid, _d, _floor in sorted(_rows, key=lambda x: x[0], reverse=True):
                if _left <= 0.005:
                    break
                if _room <= _eps:
                    continue
                _take = min(_room, _left)
                targets.append({"shot_id": _sid, "field_path": "duration_sec"})
                _hints.append("镜%s %.2fs→%.2fs（内容下限 %.2fs）"
                              % (_sid, _d, _d - _take, _floor))
                _left -= _take
            hint = ("；**修法（本轮已按镜授权 duration_sec）**：只下调下列镜头的空余时长，"
                    "不得低于括号里的内容下限（实际发声/动作时段/关键帧）——代码会同步 "
                    "duration 与时间轴，镜内 motion 时段与 kf 的 t_sec 保持不变；低于下限的"
                    "答卷整镜拒收：" + "、".join(_hints))
        else:
            hint = ("；各镜已贴近内容下限（实际发声/动作时段/关键帧），可安全省出的时长合计 "
                    "%.2fs，仍差 %.2fs——**不授权缩短镜长**；需在原文与改编权限内精简"
                    "或合并镜头内容" % (_room_total, _need - _room_total))
    else:
        msg = (f"正片总时长 {total:.1f}s < {DURATION_MIN_SEC:g}s，低于 {DURATION_MIN_SEC:g}-{DURATION_MAX_SEC:g}s 验收区间；"
               "需补充有效镜头或重新分配时长")
    return [Issue("duration_budget", "visual_risk", msg + hint,
                  field_path="total_duration",
                  shot_id=targets[0]["shot_id"] if targets else None,
                  repair_targets=targets or None,
                  repairable=bool(targets))]


# ---------------------------------------------------------------------------
# R4（2026-12-06 constraints 收敛）：相邻镜重复视觉的**唯一判定**（自
# `constraints/duplicate_shot_merge.py` 原样迁入——该纯报告约束已退场，
# gate 层是它唯一的生产消费方；阈值/词表不复制第二份）。
# ---------------------------------------------------------------------------
# 相邻镜动作文本 Jaccard 阈值（A7 WARN 阈值 0.7，重复视觉判定要更高置信）
_ADJACENT_DUP_SIM = 0.85

_SPEAKER_SUFFIX_RE = re.compile(r"(厉声|颤声|沉声|低声|大声)?(喝道|问道|答道|喊道|说道|道|说)$")


def _dup_speaker(text: str) -> str:
    """「说话人：台词」前缀提取；「听香道」归一为「听香」（口误变体会骗过同说话人判定）."""
    text = (text or "").strip()
    if "：" not in text:
        return ""
    spk = text.split("：", 1)[0].strip()
    return _SPEAKER_SUFFIX_RE.sub("", spk).strip()


def _same_location_family(shot_a: dict, shot_b: dict) -> bool:
    """同地点族判定：location 精确/包含/模糊匹配（scene_matches_location
    ≥2 字公共子串）或 scene 字段相等."""
    from shared.assets_bank import scene_matches_location
    la = (shot_a.get("location") or "").strip()
    lb = (shot_b.get("location") or "").strip()
    if la and lb and (la == lb or la in lb or lb in la
                      or scene_matches_location(la, lb)
                      or scene_matches_location(lb, la)):
        return True
    sa = (shot_a.get("scene") or "").strip()
    sb = (shot_b.get("scene") or "").strip()
    return bool(sa and sb and sa == sb)


def _is_split_shot(shot: dict) -> bool:
    try:
        index = float(shot.get("index"))
        if abs(index - round(index)) >= 1e-9:
            return True
    except (TypeError, ValueError):
        pass
    return bool(shot.get("_split_from"))


def find_adjacent_duplicate_pairs(shots: list) -> list[tuple[int, int, float]]:
    """找出视觉重复的相邻镜对 → `[(i, i+1, similarity), ...]`.

    条件（三者同时满足才计入）：
      - 非拆镜子镜（半整数 index / `_split_from`）
      - 同地点族
      - 说话人相同或一方无台词（不同人的对白不能缝进同一镜）
      - 动作文本 Jaccard ≥ `_ADJACENT_DUP_SIM`
    """
    from shared.split_similarity import jaccard_bigram, shot_action_text

    out: list[tuple[int, int, float]] = []
    if not isinstance(shots, list) or len(shots) < 2:
        return out
    for i in range(len(shots) - 1):
        a, b = shots[i], shots[i + 1]
        if not isinstance(a, dict) or not isinstance(b, dict):
            continue
        if _is_split_shot(a) or _is_split_shot(b):
            continue
        if not _same_location_family(a, b):
            continue
        sa, sb = _dup_speaker(a.get("narration_segment", "")), _dup_speaker(b.get("narration_segment", ""))
        if sa and sb and sa != sb:
            continue
        sim = jaccard_bigram(shot_action_text(a), shot_action_text(b))
        if sim < _ADJACENT_DUP_SIM:
            continue
        out.append((i, i + 1, sim))
    return out


def _adjacent_duplicate_issues(script: dict) -> list[Issue]:
    """相邻镜视觉重复 → blocking issue（v6.79，2026-09-20）.

    2026-09-19 审核发现 2：`duplicate_shot_merge` 的自动合并已被删除
    （Jaccard 相似不等于事件等价，按比例缩放 KF 会把关键帧搬离它所属的事件）。
    检测本身仍然必要——重复视觉会白占时长、拉低观感——所以缺陷改由 gate 侧
    以 blocking 上报，走**完整镜头 regen** 重写其中一镜。

    R4（2026-12-06 constraints 收敛）：`duplicate_shot_merge` 约束（纯报告，
    检测与 gate 完全同源）已退场，判定函数 `find_adjacent_duplicate_pairs()`
    迁入本模块——gate 是它唯一的生产消费方，仍只有一套阈值。
    """
    shots = [s for s in (script.get("shots") or []) if isinstance(s, dict)]
    if len(shots) < 2:
        return []
    issues: list[Issue] = []
    for _i, _j, sim in find_adjacent_duplicate_pairs(shots):
        a, b = shots[_i], shots[_j]
        issues.append(Issue(
            code="adjacent_duplicate_visuals",
            severity="visual_risk",
            message=(
                f"镜头{a.get('index')}/{b.get('index')} 相邻且视觉重复"
                f"（动作文本相似度 {sim:.0%}，同地点同说话人）——"
                "需重写其中一镜的动作/构图，不能靠自动合并（会删除后镜事件与关键帧）"
            ),
            shot_id=b.get("index"),
            related_shot_ids=[a.get("index")],
            field_path="motion_desc",
            evidence=f"jaccard={sim:.4f}",
            repairable=False,
        ))
    return issues


# ---------------------------------------------------------------------------
# Q07（2026-12-03）：Step01 确定性后置检查增强（S1-1 ~ S1-5，0 元、只读）.
#
# 这 5 项都是**确定性后置检查**：估时复用 `timecode._estimate_duration`，文本
# 相似度复用 `shared.split_similarity.jaccard_bigram`，在场判定复用
# `shared.frame_spec.is_on_screen` / `shared.spatial_contract.frame_entries_of`，
# 不新增模型调用、不写任何字段；命中的问题进 structured issues，由修复轮按
# `code` / `field_path` 的最小授权面处理（登记见 `repair_fields._REPAIR_CODE_FIELDS`）。
#
# 阈值全部是**启发式判据**（按真实踩坑样本定的最小可辨识阈值，未做统计校准）：
# 先以能确定性复现的形态拦截，误伤面靠每项下面的豁免条件收窄——不把「文本像」
# 直接当成内容结论，也不为过门放宽判据。代码不得出现具体作品的人名/情节。
#
# | 编号 | code | 严重度 |
# | S1-1 | audio_cue_narration_mismatch | hard |
# | S1-2 | ff_lf_near_duplicate | visual_risk |
# | S1-3 | speech_duration_over_shot_duration | hard |
# | S1-4 | offscreen_character_name_leak | visual_risk |
# | S1-5 | support_id_unregistered / scene_object_size_missing | advisory |
# ---------------------------------------------------------------------------
#: S1-2 同镜 ff/lf 文本近重复阈值：与 `timecode` 拆分镜自检 / `duplicate_shot_merge`
#: 的「雷同」口径同阈（0.85），不另立一套相似度阈值。
S1_FF_LF_SIM_THRESHOLD = 0.85
#: S1-2 最小比较长度（去标点后）：太短的描述相似度没有判别力，不报。
S1_FF_LF_MIN_CHARS = 12

# 静态镜判定词（静态镜 FF/LF 相似是正常的，不报冗余；自
# constraints/ff_lf_redundancy.py 原样迁入，R4 该纯报告约束已退场）
_STATIC_SHOT_MARKERS = (
    "空镜", "静止", "静态", "固定机位", "定格", "特写",
    "静止不动", "一动不动", "静立", "静坐", "静卧",
)

# 短镜下限（自 constraints/short_shot_merge.py 原样迁入：v6.49 红果下限
# 4s - 0.5s 安全裕度；R4 该纯报告约束已退场，gate 层是唯一消费方）
MIN_SHOT_DURATION_SEC = 3.5
#: S1-3 台词估时余量：TTS 实测语速/停顿与 `_estimate_duration` 的偏差安全垫。
#: 余量内不报；超出说明本镜时长放不下该台词（Step03 会超窗）。
S1_SPEECH_DURATION_MARGIN_SEC = 0.5
#: S1-5 载具类 scene_object 类别词（category 字段的确定性分类词，非作品词）。
S1_VEHICLE_CATEGORY_MARKERS = ("船", "舟", "车", "轿", "载具")

# 「人声=…」槽位（真实脚本里 `=` 与 `：` 两种写法并存，取到分号/换行为止）
_S1_AUDIO_VOICE_RE = re.compile(r"人声\s*[=:：]\s*([^；;\n]*)")
_S1_AUDIO_NO_VOICE = frozenset({"无", "-", "—", "无。"})
# 「角色名+言语动词+冒号」前缀的通用形态：仅用于**角色表缺失/角色未登记**时把
# 说话人前缀从估时正文里剥掉；角色表可用时优先走 shared.dialogue.strip_speaker_prefix
# 的精确身份实现（与 TTS 身份入口同一口径，不猜名字）。
_S1_SPEECH_LABEL_RE = re.compile(
    r"^[一-鿿]{1,6}(?:[低轻冷沉颤扬怒笑急缓朗慢]*声?)?"
    r"(?:道|说|问|答|喊|叫|叹|喝|骂|曰)(?:道|说)?[：:]\s*")
# 声明的必须是**旁白载体**（旁白/画外音/独白）——这些必须有可播正文
_S1_NARRATION_VOICE_MARKERS = ("旁白", "画外音", "内心独白", "独白")
# 声明的必须是**说话**（不是惊叫/闷哼/娇笑这类非言语发声）——这些也必须有台词
_S1_SPEECH_VERB_MARKERS = (
    "说道", "问道", "答道", "喊道", "喝道", "骂道", "念道", "唱道",
    "吩咐", "命令", "开口", "出声", "问话", "答话", "说话", "劝说",
    "质问", "威胁", "恐吓", "汇报", "禀报", "回话",
)


def _s1_has_spoken_content(text: str) -> bool:
    """正文是否含可发声字符（去掉标点/符号后至少 1 个字）."""
    return bool(re.sub(r"[^0-9A-Za-z一-鿿]", "", text or "").strip())


def _s1_strip_speaker_label(text: str, characters) -> str:
    """剥「说话人+言语动词+冒号」前缀 → 实际播出正文（与 TTS 正文入口同口径）.

    优先 `shared.dialogue.strip_speaker_prefix`（要求完整角色名逐字相等，不猜名字）；
    角色表缺失/角色未登记时退回通用前缀正则（仅用于估时，不用于身份判定）。
    返回原文表示**没有可识别前缀**——调用方据此跳过只适用于台词行的判据。
    """
    from shared.dialogue import strip_speaker_prefix

    raw = text or ""
    try:
        stripped = strip_speaker_prefix(raw, characters or [])
    except Exception:  # noqa: BLE001 - 角色表格式异常时退回通用前缀，不影响本项检测
        stripped = raw
    if stripped != raw:
        return stripped.strip()
    match = _S1_SPEECH_LABEL_RE.match(raw)
    if match:
        return raw[match.end():].strip()
    return raw


def _s1_voice_declaration(audio_cue: str):
    """解析 audio_cue 的人声声明 → ("none"|"voice"|None, 声明原文).

    None = 没有可判定的人声声明（旧格式 cue 只有音效/背景音乐），不报。
    """
    match = _S1_AUDIO_VOICE_RE.search(audio_cue or "")
    if match:
        value = match.group(1).strip().strip("。 ")
        if not value:
            return None, ""
        if value in _S1_AUDIO_NO_VOICE:
            return "none", value
        return "voice", value
    if "纯环境音" in (audio_cue or ""):
        return "none", "纯环境音"
    return None, ""


def _audio_cue_narration_issues(script: dict, shot: dict, shot_id) -> list[Issue]:
    """S1-1：audio_cue 的人声载体声明与 narration_segment 的播出正文必须一致.

    真实痛点（第 1 章第 1/2/14 镜）：`audio_cue` 写「人声=无」，`narration_segment`
    却残留「旁白：…」——声音载体声明与台词自相矛盾，拖到 Step03 才发现。
    - 声明无人声（人声=无/纯环境音）却有播出正文 → hard；
    - 声明的是旁白/说话人声（旁白载体或明确言语动词），却没有播出正文 → hard。
      非言语发声（惊叫/闷哼/娇笑等）不在此列：它们本来就不产生 TTS 台词。
    两侧字段都可能写错，修复授权两侧都最窄（见 `_REPAIR_CODE_FIELDS`）。
    """
    from shared.dialogue import strip_narration_label

    cue = str(shot.get("audio_cue") or "").strip()
    if not cue:
        return []
    declared, value = _s1_voice_declaration(cue)
    if declared is None:
        return []
    narration = str(shot.get("narration_segment") or "")
    spoken = _s1_strip_speaker_label(
        strip_narration_label(narration), script.get("characters") or [])
    has_text = _s1_has_spoken_content(spoken)
    label = f"镜头{shot.get('index')}"
    if declared == "none" and has_text:
        return [Issue(
            code="audio_cue_narration_mismatch", severity="hard",
            message=(
                f"{label} audio_cue 声明人声「{value}」（无人声），但 narration_segment "
                f"有实际播出正文（{len(spoken)} 字）——声音载体声明与台词自相矛盾。"
                "修法二选一：①若本镜确实无人声，清空 narration_segment（并复核字幕/时间轴）；"
                "②若台词要保留，把 audio_cue 的「人声=…」改成实际说话人或旁白载体。"),
            shot_id=shot_id, field_path="audio_cue",
            evidence=cue[:180], repairable=True)]
    if declared == "voice" and not has_text:
        speech_declared = (
            any(marker in value for marker in _S1_NARRATION_VOICE_MARKERS)
            or any(marker in value for marker in _S1_SPEECH_VERB_MARKERS))
        if speech_declared:
            return [Issue(
                code="audio_cue_narration_mismatch", severity="hard",
                message=(
                    f"{label} audio_cue 声明人声「{value}」，但 narration_segment "
                    "没有可播出的台词/旁白正文——Step03 不会产出这些人声。"
                    "修法二选一：①补写台词/旁白正文；②把 audio_cue 的人声改成「无」。"),
                shot_id=shot_id, field_path="narration_segment",
                evidence=cue[:180], repairable=True)]
    return []


def _s1_frame_state_signature(shot: dict, text: str) -> dict:
    """帧描述的**姿态/动作签名**（复用 Step01 既有状态抽取口径）.

    只用于给 S1-2 做「动作/姿态无实质变化」的必要判据：签名不同 = 有可证明的
    姿态/头部/表情变化，不报近重复；签名相同也不能证明动作真的一样（该状态表
    只覆盖有限词表），所以它是收窄误报的豁免条件，不是充分判据。
    """
    from step01_script_gen.state_updates import extract_states

    states = extract_states(text, _char_names(shot))
    return {name: tuple(sorted(fields.items())) for name, fields in states.items()}


def _ff_lf_near_duplicate_issues(shot: dict, shot_id) -> list[Issue]:
    """S1-2：同镜 ff_desc 与 lf_desc 文本雷同 → 首尾帧无动作差（visual_risk）.

    真实痛点（第 1/5 镜）：同镜首尾帧描述高度雷同，生图几乎复刻，图生视频没有
    动作可插值。既有 `_adjacent_duplicate_issues` 只查相邻两镜，不查同镜首尾帧。

    - 相似度：`shared.split_similarity.jaccard_bigram`（与 timecode 拆镜自检同源），
      在 `_kf_clean_text` 规范化（去标点/角色锚定块）后比较；
    - 「动作/姿态无实质变化」：`state_updates.extract_states` 的逐角色姿态/头部/
      表情签名或 `_pose_categories` 有差异 → 不报；
    - 显式静镜（K3 同口径静态标记）不报——静态镜本就该首尾一致，不强制改写。
    """
    from shared.split_similarity import jaccard_bigram

    ff = str(shot.get("ff_desc") or "").strip()
    lf = str(shot.get("lf_desc") or "").strip()
    if not ff or not lf:
        return []
    clean_ff, clean_lf = _kf_clean_text(ff), _kf_clean_text(lf)
    if min(len(clean_ff), len(clean_lf)) < S1_FF_LF_MIN_CHARS:
        return []
    # 显式静镜豁免：静态镜 FF/LF 相似是正常的，不报冗余（原与
    # constraints.ff_lf_redundancy（K3）共用同一静态标记源；R4 该纯报告约束
    # 已退场，词表唯一事实源随迁至本模块）。
    motion = str(shot.get("motion_desc") or "")
    if any(marker in f"{ff}{lf}{motion}" for marker in _STATIC_SHOT_MARKERS):
        return []
    sim = jaccard_bigram(clean_ff, clean_lf)
    if sim < S1_FF_LF_SIM_THRESHOLD:
        return []
    if _s1_frame_state_signature(shot, ff) != _s1_frame_state_signature(shot, lf):
        return []
    if _pose_categories(ff) != _pose_categories(lf):
        return []
    return [Issue(
        code="ff_lf_near_duplicate", severity="visual_risk",
        message=(
            f"镜头{shot.get('index')} ff_desc 与 lf_desc 规范化后相似度 {sim:.0%} "
            f"≥ {S1_FF_LF_SIM_THRESHOLD:.0%}，且姿态/动作无实质变化——首尾帧会长得"
            "几乎一样，图生视频没有动作差可插值。修法二选一：①把 lf_desc 改写成本镜"
            "动作结束态（姿态/位置/可见动作必须推进，并与 motion_desc 一致）；"
            "②若本镜确实是显式静镜，在 ff_desc/motion_desc 写明「固定机位/静止」等"
            "静态标记。"),
        # 定位取 ff_desc（成对判据的另一半是 lf_desc，文案已点名）；精确成对目标
        # 同时授权 ff_desc 与 lf_desc。
        shot_id=shot_id, field_path="ff_desc",
        evidence=f"jaccard={sim:.4f}",
        repair_targets=[
            {"shot_id": str(shot_id), "field_path": "ff_desc"},
            {"shot_id": str(shot_id), "field_path": "lf_desc"},
        ],
        repairable=True)]


def _speech_duration_issues(script: dict, shot: dict, shot_id) -> list[Issue]:
    """S1-3：单镜台词估时（已剥说话人前缀）+ 余量 > 本镜 duration_sec → hard.

    真实痛点（第 1 章第 12/13 镜）：台词估时 9.95s / 7.45s，本镜只有 6s；总时长
    未超 15s 上限所以旧检查放行，到 Step03 TTS 必然超窗。判据只用 Step01 既有
    估时口径（`timecode._estimate_duration`，TTS 正文=剥前缀后的文本），不另立
    一套语速表。

    边界（避免误伤）：只查**带说话人前缀的台词行**（无前缀）说明时长本就由同一
    估时推导，本项不重复判定；估时触到 `MIN_SHOT_DURATION` 下限时余量无意义，跳过。
    """
    from shared.dialogue import has_dialogue, strip_narration_label
    from shared.speech_execution import plan_declares_contract
    from step01_script_gen.timecode import MIN_SHOT_DURATION, _estimate_duration

    # v1 的播出文本按窗口分片，整句不一定由本镜独自承担。结构和覆盖仍由原生发声门校验。
    speech = shot.get("speech")
    windows = speech.get("windows") if isinstance(speech, dict) else None
    if isinstance(windows, list) and windows and plan_declares_contract(script.get("chapter_outline")):
        return []

    narration = str(shot.get("narration_segment") or "")
    text = strip_narration_label(narration)
    if not text or not has_dialogue(text):
        return []
    spoken = _s1_strip_speaker_label(text, script.get("characters") or [])
    if spoken == text:
        return []  # 无「说话人前缀」可剥 → 不是本项覆盖的台词行（时间轴自身估时已含整句）
    if not _s1_has_spoken_content(spoken):
        return []
    try:
        duration = float(shot.get("duration_sec") or shot.get("duration") or 0)
    except (TypeError, ValueError):
        return []
    if duration <= 0:
        return []
    estimate = float(_estimate_duration(spoken))
    if estimate <= float(MIN_SHOT_DURATION) + 1e-9:
        return []  # 触到最小镜长下限：时长由 MIN_SHOT_DURATION 决定，余量判据不适用
    needed = estimate + S1_SPEECH_DURATION_MARGIN_SEC
    if needed <= duration + 1e-9:
        return []
    return [Issue(
        code="speech_duration_over_shot_duration", severity="hard",
        message=(
            f"镜头{shot.get('index')} 台词（已剥离说话人前缀）估时 {estimate:.2f}s + "
            f"{S1_SPEECH_DURATION_MARGIN_SEC:.1f}s 余量 = {needed:.2f}s > 本镜时长 "
            f"{duration:.2f}s——Step03 TTS 会超出镜窗被截断/被迫加速。"
            f"修法二选一：①把本镜 duration_sec 提到 ≥ {needed:.2f}s（不超过单镜上限）；"
            "②拆镜或精简台词（不得静默截断发声）。"),
        shot_id=shot_id, field_path="duration_sec",
        evidence=(f"estimate={estimate:.2f} margin={S1_SPEECH_DURATION_MARGIN_SEC} "
                  f"duration={duration:.2f}"),
        repairable=True)]


def has_physical_character_mention(text: str, name: str, *, allow_optical_depictions: bool = False) -> bool:
    """Only a tightly bound depiction can be removed from entity-name detection.

    Every other occurrence remains a potential actual character mention.
    Optical depictions remain a legacy-only exception; a real visible person
    may cast a shadow or reflection.
    """
    if not name or name not in text:
        return False
    suffixes = "遗像|画像|肖像|牌位|灵位|雕像|塑像|铜像|石像"
    if allow_optical_depictions:
        suffixes += "|剪影|倒影"
    depiction = re.compile(rf"{re.escape(name)}的?(?:{suffixes})")
    return name in depiction.sub("", text)


def _offscreen_name_leak_issues(script: dict, shot: dict, shot_id) -> list[Issue]:
    """S1-4：未上镜/画外角色名泄漏进视觉描述或 prompt → visual_risk.

    真实痛点（「粉红大象」类）：画面描述写「某人在画外/不见某人」时，生图模型
    看到人名会直接把人画进画面；即使是否定/画外措辞也会被画出来。

    - 逐帧（ff/lf）：该帧 `frame_layouts` 里 on_screen=false 或未登记为在场的
      角色名出现在本帧 desc；
    - prompt（镜头级聚合描述）：本镜**任何帧**都未上镜的角色名出现在 prompt。
    只在 `frame_layouts` 存在时判定（旧格式无法确定逐帧在场，交给既有布局检查，
    不在此猜）；角色名来自输入（char_layout/frame_layouts/characters），不写死。
    """
    frame_layouts = shot.get("frame_layouts")
    if not isinstance(frame_layouts, dict):
        return []
    from shared.frame_spec import is_on_screen
    from shared.spatial_contract import frame_entries_of

    frames = dict(frame_entries_of(shot))
    if not frames:
        return []
    roster: set = set()
    on_screen_any: set = set()
    for entries in frames.values():
        for entry in entries:
            name = str(entry.get("name") or "").strip()
            if not name:
                continue
            roster.add(name)
            if is_on_screen(entry):
                on_screen_any.add(name)
    roster.update(name for name in _char_names(shot) if name)
    chapter_names = {
        str(item.get("identifier") or item.get("name") or "").strip()
        for item in (script.get("characters") or []) if isinstance(item, dict)}
    canon_map = _build_character_canonical_map(
        script.get("characters") if isinstance(script, dict) else None
    )
    def _mask_present_names(txt: str, names: set[str]) -> str:
        out = txt
        for pn in sorted((n for n in names if n), key=len, reverse=True):
            out = out.replace(pn, "\x00")
        return out

    known = (roster | chapter_names | set(canon_map.keys())) - {""}
    label = f"镜头{shot.get('index')}"
    issues: list[Issue] = []
    for frame_id, field_path in (("ff", "ff_desc"), ("lf", "lf_desc")):
        entries = frames.get(frame_id)
        text = str(shot.get(field_path) or "").strip()
        if not entries or not text:
            continue
        present = {str(entry.get("name") or "").strip()
                   for entry in entries if is_on_screen(entry)}
        present_entities = {canon_map.get(n, n) for n in present}
        masked_text = _mask_present_names(text, present)
        seen_entities: set[str] = set()
        for name in sorted(known):
            entity = canon_map.get(name, name)
            if entity in present_entities or entity in seen_entities:
                continue
            if name not in masked_text:
                continue
            if not has_physical_character_mention(masked_text, name, allow_optical_depictions=True):
                continue
            seen_entities.add(entity)
            issues.append(Issue(
                code="offscreen_character_name_leak", severity="visual_risk",
                message=(
                    f"{label} 的 {field_path} 出现「{name}」，但该角色在本帧 "
                    f"frame_layouts.{frame_id} 中未登记为在场（on_screen=false 或本帧"
                    "未上镜）——生图模型看到名字会把人画进画面（画外/否定措辞同样会被"
                    f"画出来）。修法二选一：①改写 {field_path}，用「画外/身后」等泛称"
                    f"且不写角色名；②若该角色确实要在本帧画面中，给 frame_layouts.{frame_id} "
                    "补该角色条目并置 on_screen=true、补齐构图。"),
                shot_id=shot_id, frame_id=frame_id, entity_id=name,
                field_path=field_path, evidence=text[:160],
                repair_targets=[
                    {"shot_id": str(shot_id), "field_path": field_path},
                    {"shot_id": str(shot_id), "field_path": f"frame_layouts.{frame_id}"},
                ],
                repairable=True))
    prompt = str(shot.get("prompt") or "").strip()
    if prompt:
        on_screen_entities = {canon_map.get(n, n) for n in on_screen_any}
        masked_prompt = _mask_present_names(prompt, on_screen_any)
        seen_prompt_entities: set[str] = set()
        for name in sorted(known):
            entity = canon_map.get(name, name)
            if entity in on_screen_entities or entity in seen_prompt_entities:
                continue
            if name not in masked_prompt:
                continue
            if not has_physical_character_mention(masked_prompt, name, allow_optical_depictions=True):
                continue
            seen_prompt_entities.add(entity)
            issues.append(Issue(
                code="offscreen_character_name_leak", severity="visual_risk",
                message=(
                    f"{label} 的 prompt 出现「{name}」，但该角色在本镜任何帧的 "
                    "frame_layouts 中都不在场（on_screen=false / 未上镜）——prompt 是"
                    "逐帧生图的聚合描述，写到名字会让模型把画外角色画进画面。"
                    "修法二选一：①改写 prompt，用画外指代/泛称且不写角色名；"
                    "②若该角色确实在本镜出镜，先在对应帧 frame_layouts 登记 "
                    "on_screen=true 再保留名字。"),
                shot_id=shot_id, entity_id=name, field_path="prompt",
                evidence=prompt[:160],
                repair_targets=[
                    {"shot_id": str(shot_id), "field_path": "prompt"},
                    {"shot_id": str(shot_id), "field_path": "frame_layouts"},
                ],
                repairable=True))
    return issues


# ---------------------------------------------------------------------------
# 同镜发声声明 ↔ 出镜名单 ↔ 播出文本（`speech_execution.v1` 声明后启用）
# ---------------------------------------------------------------------------
#: 窗口声明「说话人在画面里」的**结构证据**：`speaker_visibility=on_screen`，或嘴部
#: 可见/被遮挡（遮挡也说明人在画面内，只是嘴被挡住）。`unknown` 不构成在场声明。
_SPEECH_IN_FRAME_MOUTH = frozenset({"visible", "obscured"})


def _shot_on_screen_names(shot: dict) -> set:
    """该镜 `frame_layouts` 的**出镜**名单（ff/lf/kfs 并集；`on_screen` 缺省在场）.

    只读；`on_screen` 缺省判定复用 `shared.frame_spec.is_on_screen`（全仓唯一实现），
    不在这里另写 `get("on_screen", ...)` 的第二份口径。
    """
    from shared.frame_spec import is_on_screen

    layout = shot.get("frame_layouts") if isinstance(shot, dict) else None
    if not isinstance(layout, dict):
        return set()
    rows: list = []
    for key in ("ff", "lf"):
        value = layout.get(key)
        if isinstance(value, list):
            rows.append(value)
    kfs = layout.get("kfs")
    if isinstance(kfs, list):
        rows.extend(row for row in kfs if isinstance(row, list))
    names: set = set()
    for row in rows:
        for entry in row:
            if not isinstance(entry, dict) or not is_on_screen(entry):
                continue
            name = str(entry.get("name") or "").strip()
            if name:
                names.add(name)
    return names


def _removable_mouth_actor(shot, actor, characters, execution) -> bool:
    """仅凭完整布局与明确身份确认离画。缺数据、别名在场或窗口声明在场时保留事实。"""
    from shared import speech_execution as se
    from shared.dialogue import character_name_map
    from step01_script_gen.repair_fields import _validate_frame_layouts_invariant

    if (execution.get("status") != se.STATUS_RESOLVED or not isinstance(actor, str)
            or not actor.strip() or _validate_frame_layouts_invariant(shot)):
        return False
    entry = execution["shots"].get(shot.get("index"), {})
    if not any(b["actor"] == actor for b in entry.get("mouth_blocks", ())):
        return False
    try:
        names = character_name_map(characters)
    except ValueError:
        return False
    layout = shot["frame_layouts"]
    rows = [item for frame in (layout["ff"], *layout["kfs"], layout["lf"]) for item in frame]
    if not rows or any(not isinstance(item["name"], str)
                       or not isinstance(item.get("on_screen", True), bool) for item in rows):
        return False
    if actor not in names and not any(item["name"] == actor for item in rows):
        return False
    identity = names.get(actor, actor)
    if identity in {names.get(name, name) for name in _shot_on_screen_names(shot)}:
        return False
    for window in entry.get("windows", ()):
        speaker = window.get("speaker")
        if (names.get(speaker, speaker) == identity
                and window.get("voice_delivery") == se.DELIVERY_SPOKEN
                and (window.get("speaker_visibility") == se.SPEAKER_ON_SCREEN
                     or window.get("mouth_visibility") in _SPEECH_IN_FRAME_MOUTH)):
            return False
    return True


def _speech_text_carried(text: str, shot_texts) -> bool:
    """播出文本能否在本镜正文里找到（**确定性、无相似度匹配**）.

    两级都是既有保真口径：① 逐字包含；② 按 `plan_feasibility.voice_text_key` 的
    保真键（省略号折叠 + 删标点/空白，其余逐字保留）包含——只归一排版，不做近似匹配。
    """
    text = str(text or "").strip()
    if not text:
        return True
    candidates = [str(t or "") for t in shot_texts if str(t or "").strip()]
    if not candidates:
        return False
    if any(text in candidate for candidate in candidates):
        return True
    from step01_script_gen.plan_feasibility import voice_text_key

    key = voice_text_key(text)
    if not key:
        return True
    if any(key in voice_text_key(candidate) for candidate in candidates):
        return True
    # 正文写入前经 `sanitize_narration` 做合规替换（如「杀人」→「出人命」），窗口
    # 播出文本取自原稿；两侧做同向合规归一后再比保真键，避免词表命中导致逐字比对
    # 必死锁。只做既有合规归一，不删词、不做近似匹配。
    from shared.content_safety import sanitize_narration

    safe_key = voice_text_key(sanitize_narration(text))
    if not safe_key:
        return True
    return any(safe_key in voice_text_key(sanitize_narration(candidate))
               for candidate in candidates)


def _build_character_canonical_map(characters) -> dict[str, str]:
    """根据 script['characters'] 的 identifier、aliases 与全局唯一 address_forms(by=='') 构造实体等价映射."""
    canon_map: dict[str, str] = {}
    term_owners: dict[str, list[str]] = {}
    for c in (characters or []):
        if not isinstance(c, dict):
            continue
        ident = str(c.get("identifier") or c.get("name") or "").strip()
        if not ident:
            continue
        canon_map.setdefault(ident, ident)
        for alias in (c.get("aliases") or []):
            a = str(alias or "").strip()
            if a and a != ident:
                owners = term_owners.setdefault(a, [])
                if ident not in owners:
                    owners.append(ident)
        for form in (c.get("address_forms") or []):
            if not isinstance(form, dict):
                continue
            t = str(form.get("term") or "").strip()
            b = str(form.get("by") or "").strip()
            if t and b == "" and t != ident:
                owners = term_owners.setdefault(t, [])
                if ident not in owners:
                    owners.append(ident)
    for term, owners in term_owners.items():
        if len(owners) == 1 and term not in canon_map:
            canon_map[term] = owners[0]
    return canon_map


def _speech_layout_sync_issues(script: dict) -> list[Issue]:
    """同镜发声/出镜/播出文本一致性（**只在脚本声明 `speech_execution.v1` 时启用**）.

    背景：台词落点/文本跨度已有硬门（`plan_feasibility` 的 contract_checks、
    `audio_cue_narration_mismatch` 等），但「谁在画面里说话」「窗口文本是否真的
    播出在本镜」「字幕与旁白是否同一份口径」在 Step01 提交点没有确定性判据——
    这些矛盾会一路烧到 Step03（TTS 读不到窗口文本）与 Step04（字幕对不上人声）。

    判据（只读；说话人/文本切片/区间一律来自 `resolve_speech_execution` 的解析结果，
    不在这里重算）：

    1. `speech_speaker_not_on_screen`（hard）：`spoken` 窗口声明说话人在画内
       （`speaker_visibility=on_screen`，或 `mouth_visibility` 为 visible/obscured），
       但本镜 `frame_layouts` 出镜名单里没有这个人。**画外对白不在此列**：结构显式
       声明了 `off_screen` / `out_of_frame` 时不要求出镜
       （`shared/speech_execution.py` 文档 A5 的合法形态），不因「不在名单」拒收。
    2. `mouth_block_actor_not_on_screen`（hard）：`mouth_blocks[].actor` 不在出镜
       名单。占嘴区间的语义是「画面里这个人这段时间不能开口」；人不在画面里，该
       声明既约束不了口型也无法被观众看见，属于两份结构声明互相矛盾。
    3. `speech_window_text_not_in_shot_text`（hard）：窗口播出文本（`text_span` 的
       切片）在本镜 `narration_segment` / `subtitle` 里都找不到。承载判据见
       `_speech_text_carried`（复用既有保真键，不做相似度匹配）。
    4. `subtitle_narration_mismatch`（hard）：Director 两个字段须分别等于冻结发声窗口
       的字幕与旁白投影，旧路径则要求非空 `subtitle` 与 `narration_segment` 一致。
       字幕是播出文本的字面投影，两份口径不允许分叉
       （确定性归一 + 镜像由 `constraints/narration_subtitle_consistency` 负责；
       走到质量门仍不一致说明该归一没有作用到本稿）。
    5. `speech_mouth_conflict`（visual_risk）：同一 actor 的占嘴区间与 `spoken`
       窗口重叠。**判据单源在 `shared.speech_execution._structural_problems`**，这里
       只把它已经算出的 reject 记录转成质量门 Issue，不重建重叠判定。

    旧稿（`legacy_unclassified` / `missing`）直接返回 `[]`：没有结构化窗口时
    「没声明」不是「声明错了」（与 `shared.speech_execution` 的 legacy 口径一致）。
    """
    from shared import speech_execution as _se

    from step01_script_gen.director_projection import is_director_projection

    director = is_director_projection(script)
    plan = script.get("chapter_outline") if isinstance(script, dict) else None
    execution = _se.resolve_speech_execution(script, plan=plan)
    status = str((execution or {}).get("status") or "")
    if status in (_se.STATUS_LEGACY, _se.STATUS_MISSING):
        return []
    shot_map: dict = {}
    for shot in (script or {}).get("shots") or []:
        if isinstance(shot, dict) and shot.get("index") is not None:
            shot_map[shot.get("index")] = shot
    canon_map = _build_character_canonical_map(
        script.get("characters") if isinstance(script, dict) else None
    )
    issues: list[Issue] = []
    for index, entry in (execution.get("shots") or {}).items():
        shot = shot_map.get(index)
        if not isinstance(shot, dict):
            continue
        label = "镜头%s" % index
        roster = _shot_on_screen_names(shot)
        roster_entities = {canon_map.get(n, n) for n in roster}
        declared_layout = isinstance(shot.get("frame_layouts"), dict)
        narration = str(shot.get("narration_segment") or "")
        subtitle = str(shot.get("subtitle") or "")
        for window in entry.get("windows") or []:
            if not isinstance(window, dict):
                continue
            speaker = str(window.get("speaker") or "").strip()
            delivery = str(window.get("voice_delivery") or "")
            claims_in_frame = (
                str(window.get("speaker_visibility") or "") == _se.SPEAKER_ON_SCREEN
                or str(window.get("mouth_visibility") or "") in _SPEECH_IN_FRAME_MOUTH)
            if (speaker and delivery == _se.DELIVERY_SPOKEN and claims_in_frame
                    and declared_layout
                    and canon_map.get(speaker, speaker) not in roster_entities):
                issues.append(Issue(
                    code="speech_speaker_not_on_screen", severity="hard",
                    message=(
                        f"{label} 的发声窗口声明 {speaker} 在画内开口"
                        f"（speaker_visibility={window.get('speaker_visibility')}、"
                        f"mouth_visibility={window.get('mouth_visibility')}），但本镜 "
                        "frame_layouts 出镜名单里没有这个角色（出镜："
                        f"{'、'.join(sorted(roster)) or '无'}）。"
                        f"修法二选一：①在对应帧 frame_layouts 补 {speaker} 的在场条目"
                        "并补齐构图/姿态；②若这条声音本来就是画外对白，把窗口的 "
                        "speaker_visibility 改成 off_screen、mouth_visibility 改成 "
                        "out_of_frame。"),
                    shot_id=index, entity_id=speaker, field_path="speech.windows",
                    evidence=str(window.get("voice_ref") or ""),
                    repair_targets=[{"shot_id": str(index),
                                     "field_path": "speech.windows"}],
                    repairable=True))
            text = str(window.get("text") or "")
            if text and not _speech_text_carried(text, (narration, subtitle)):
                issues.append(Issue(
                    code="speech_window_text_not_in_shot_text", severity="hard",
                    message=(
                        f"{label} 的发声窗口「{str(window.get('voice_ref') or '')}」"
                        f"播出文本（{len(text)} 字）在本镜 narration_segment / subtitle "
                        "里都找不到——Step03 按本镜正文合成，这段声音会读不到或读错。"
                        f"须让本镜正文逐字承载该窗口文本（窗口文本：{text[:24]}…）。"),
                    shot_id=index, entity_id=str(window.get("speaker") or ""),
                    field_path="narration_segment", evidence=text[:180],
                    repair_targets=[{"shot_id": str(index),
                                     "field_path": "narration_segment"}],
                    repairable=True))
        for block in entry.get("mouth_blocks") or []:
            if not isinstance(block, dict):
                continue
            actor = str(block.get("actor") or "").strip()
            if not actor or not declared_layout or canon_map.get(actor, actor) in roster_entities:
                continue
            removable = _removable_mouth_actor(shot, actor, script.get("characters"), execution)
            issues.append(Issue(
                code="mouth_block_actor_not_on_screen", severity="hard",
                message=(
                    f"{label} 的占嘴区间 actor={actor}（{block.get('start_sec')}–"
                    f"{block.get('end_sec')} 秒「{block.get('reason')}」）不在本镜 "
                    "frame_layouts 出镜名单里（出镜："
                    f"{'、'.join(sorted(roster)) or '无'}）。请核实并补齐对应帧的在场角色与动作。"
                    + ("若确与画面无关，也可只删该角色的无效占嘴声明，保留其他条目与窗口归属。"
                       if removable else "现有证据不足以删除占嘴声明，须保留占嘴事实。")),
                shot_id=index, entity_id=actor, field_path="speech.mouth_blocks",
                evidence=str(block.get("reason") or "")[:120],
                repair_targets=[{"shot_id": str(index),
                                 "field_path": "speech.mouth_blocks"}],
                repairable=True))
        if director:
            expected_narration, expected_subtitle = _se.render_director_speech_text(
                (window.get("text", ""), execution["voices"].get(window.get("voice_ref"), {}).get("kind"),
                 window.get("speaker", ""))
                for window in entry.get("windows") or []
            )
            mismatch = (narration, subtitle) != (expected_narration, expected_subtitle)
            detail = "字幕和旁白须准确投影冻结发声窗口；字幕不包含说话人标签。"
        else:
            mismatch = subtitle.strip() and subtitle.strip() != narration.strip()
            detail = "（字幕是播出文本的字面投影，Step04 会按字幕出片、Step03 按正文合成）——须让两者逐字一致（以 narration_segment 为准镜像到 subtitle）。"
        if mismatch:
            issues.append(Issue(
                code="subtitle_narration_mismatch", severity="hard",
                message=f"{label} 的 subtitle 与 narration_segment 不是同一份播出文本" + detail,
                shot_id=index, field_path="subtitle",
                evidence=("subtitle=%r narration=%r" % (subtitle[:60], narration[:60]))[:200],
                repair_targets=[{"shot_id": str(index), "field_path": "subtitle"},
                                {"shot_id": str(index),
                                 "field_path": "narration_segment"}],
                repairable=True))
    for problem in (execution.get("problems") or []):
        if not isinstance(problem, dict):
            continue
        if str(problem.get("code") or "") != "speech_mouth_conflict":
            continue
        shot_index = problem.get("shot_index")
        issues.append(Issue(
            code="speech_mouth_conflict", severity="visual_risk",
            message=str(problem.get("reason") or "同镜占嘴区间与开口区间重叠"),
            shot_id=shot_index,
            entity_id=str(problem.get("actor") or ""),
            field_path="speech.mouth_blocks",
            evidence=("actor=%s voice_ref=%s overlap=[%s,%s)" % (
                problem.get("actor"), problem.get("voice_ref"),
                problem.get("overlap_start"), problem.get("overlap_end"))),
            repair_targets=[{"shot_id": str(shot_index),
                             "field_path": "speech.windows"}],
            repairable=True))
    return issues


# ---------------------------------------------------------------------------
# WP3-G3（2026-12-10）：大纲必达信息交付校验（`required_facts` → 承载镜头 → 载体文本）
# ---------------------------------------------------------------------------
#: 事实承载声明里**多条载体**的分隔（与 `presentation_contract.plan_from_view` 写回的
#: 多承载写法一致：`B1/画面、B3/台词1`）
_FACT_CARRIER_SEP = re.compile("[；;、]")
#: 承载种类（与 `presentation_contract.CARRIER_KINDS` 同值；检测器内部只做归一，
#: 需要与视图对齐时直接用 `pc.KIND_*` 常量，不复制共享模块的映射表）
_FC_VISUAL = "visual"
_FC_DIALOGUE = "dialogue"
_FC_NARRATION = "narration"
_FC_CARD = "screen_card"
#: 「这一镜画面到底拍什么」的自由文本——载体文本一致性判据的取数面
_FC_VISUAL_TEXT_FIELDS = ("ff_desc", "lf_desc", "motion_desc", "prompt", "content")
#: 修复授权面：只点名该镜**真实存在**的字段（`validate_repair_targets` 判死路径）
_FC_VISUAL_REPAIR_FIELDS = ("motion_desc", "prompt", "ff_desc", "lf_desc")
_FC_VOICE_REPAIR_FIELDS = ("narration_segment", "subtitle")
#: 判据单位最短归一长度：`shares_terms` 要求 ≥2 个不同二字要素，短于 4 字的单位
#: 在数学上不可能命中——计入分母只会制造误报（跳过是「判不了」，不是「判为没有」）
_FC_MIN_UNIT_CHARS = 4


def _fc_units(script: dict) -> list:
    """参与交付判定的承载单位：hook 与全部镜头（hook 同样是成片里有 plan_refs 的镜头）."""
    units: list = []
    hook = script.get("hook") if isinstance(script, dict) else None
    if isinstance(hook, dict):
        units.append(hook)
    units.extend(s for s in (script.get("shots") or []) if isinstance(s, dict))
    return units


def _fc_refs(shot: dict) -> tuple:
    """`shot.plan_refs` → `(beats, lines)` 两个 int 集合；缺失/非法当空集.

    编号读数**复用**事件履约契约的 `coerce_ref_index`（接受 int / 数字串 / `B1` 前缀
    写法），不在这里另建一套编号识别口径；越界/非编号由 `check_event_contract` 报。
    """
    from step01_script_gen.plan_feasibility import coerce_ref_index

    beats: set = set()
    lines: set = set()
    refs = shot.get("plan_refs") if isinstance(shot, dict) else None
    if not isinstance(refs, dict):
        return beats, lines
    for key, tag, target in (("beats", "B", beats), ("lines", "D", lines)):
        for raw in refs.get(key) or []:
            try:
                value = coerce_ref_index(raw, tag)
            except Exception:  # noqa: BLE001  单个编号读数异常不能拖垮整章检测
                value = None
            if value:
                target.add(int(value))
    return beats, lines


def _fc_carrier_item(kind: str, uid: str, **fields):
    """归一化的单条载体：`{kind, beat, index, label}`；未知种类 → `None`."""
    item = {"kind": kind, "beat": None, "index": None, "label": uid}
    item.update(fields)
    return item


def _fc_from_view(plan: dict, n_facts: int):
    """`presentation_contract` 视图 → 每条事实的载体（v6 结构化绑定是权威读数）.

    返回 `[[{kind, beat, index, label}...], ...]`（与 `required_facts` 同序）；视图读不
    出来 / 事实数对不上 → `None`（退回旧形状文案解析）。解析不出的绑定（`kind=invalid`）
    在这里跳过：那是计划层 `parse_view`/`view_problems` 的关系缺口，质量门不重复判，
    也不伪造一条「已交付」。
    """
    from shared import presentation_contract as pc

    try:
        view, problems = pc.view_from_plan(plan)
    except Exception:  # noqa: BLE001  读取失败按「不可读」处理，退回文案解析
        return None
    if not view or problems:
        return None
    frozen = [f for f in (view.get("frozen_facts") or []) if isinstance(f, dict)]
    if len(frozen) != n_facts:
        return None
    beat_index: dict = {}
    for i, beat in enumerate(view.get("beats") or [], 1):
        if isinstance(beat, dict) and str(beat.get("uid") or ""):
            beat_index[str(beat.get("uid"))] = i
    voice_index: dict = {"dialogue": {}, "narration": {}}
    for kind, key in ((pc.KIND_DIALOGUE, "dialogue_units"),
                      (pc.KIND_NARRATION, "narration_units")):
        for i, unit in enumerate(view.get(key) or [], 1):
            if isinstance(unit, dict) and str(unit.get("uid") or ""):
                voice_index[kind][str(unit.get("uid"))] = i
    beat_of_voice: dict = {}
    for i, beat in enumerate(view.get("beats") or [], 1):
        voice = beat.get("voice_ref") if isinstance(beat, dict) else None
        if isinstance(voice, dict) and str(voice.get("uid") or ""):
            beat_of_voice.setdefault(str(voice.get("uid")), i)
    card_beat: dict = {}
    card_index: dict = {}
    card_text: dict = {}
    for i, card in enumerate(view.get("screen_cards") or [], 1):
        if isinstance(card, dict) and (uid := pc.ref_uid(card)):
            card_beat[uid] = beat_index.get(str(card.get("beat_uid") or ""))
            card_index[uid] = i
            card_text[uid] = str(card.get("text") or "")
    by_uid: dict = {}
    for binding in view.get("fact_bindings") or []:
        if not isinstance(binding, dict):
            continue
        carriers: list = []
        for ref in binding.get("carriers") or []:
            if not isinstance(ref, dict):
                continue
            kind = str(ref.get("kind") or "")
            uid = str(ref.get("uid") or "")
            if kind == pc.KIND_INVALID or not uid:
                continue
            if kind == pc.KIND_VISUAL:
                beat = beat_index.get(uid)
                carriers.append(_fc_carrier_item(
                    kind, uid, beat=beat,
                    label=("B%d/画面" % beat) if beat else uid))
            elif kind in (pc.KIND_DIALOGUE, pc.KIND_NARRATION):
                tag = "台词" if kind == pc.KIND_DIALOGUE else "旁白"
                index = voice_index[kind].get(uid)
                beat = beat_of_voice.get(uid)
                if beat and index:
                    label = "B%d/%s%d" % (beat, tag, index)
                elif index:
                    label = "%s%d" % (tag, index)
                else:
                    label = uid
                carriers.append(_fc_carrier_item(
                    kind, uid, beat=beat, index=index, label=label))
            elif kind == pc.KIND_CARD:
                beat = card_beat.get(uid)
                index = card_index.get(uid)
                carriers.append(_fc_carrier_item(
                    kind, uid, beat=beat, index=index, text=card_text.get(uid, ""),
                    label=("B%d/卡片%d" % (beat, index or 0)) if beat else uid))
        by_uid[str(binding.get("fact_uid") or "")] = carriers
    return [by_uid.get(str(f.get("uid") or ""), []) for f in frozen]


def _fc_from_text(plan: dict, facts: list):
    """旧形状事实条目的 `｜承载：B{n}/画面|台词k|旁白k` → 每条事实的载体.

    与 `presentation_contract._view_from_legacy_plan` / 计划契约门同一文法
    （`parse_carrier_decl`）；多承载按 `、`/`；` 分隔（与 `plan_from_view` 写回一致）。
    `卡片` 载体只有 v6 结构化绑定才带编号文法，文本路径不可解析 → 该条标 `unresolved`，
    整条事实没有可解析载体时由调用方跳过（不伪造 hard）。
    """
    from step01_script_gen.plan_feasibility import fact_carrier, parse_carrier_decl

    kind_cn = {"画面": _FC_VISUAL, "台词": _FC_DIALOGUE, "旁白": _FC_NARRATION}
    rows: list = []
    for fact in facts:
        carriers: list = []
        for one in _FACT_CARRIER_SEP.split(fact_carrier(fact) or ""):
            one = str(one or "").strip()
            if not one:
                continue
            parsed = parse_carrier_decl(one)
            kind = kind_cn.get(parsed[1]) if parsed else ""
            if not parsed or not kind:
                carriers.append({"kind": "", "beat": None, "index": None,
                                 "label": one})
                continue
            beat, _kind_cn, index = parsed
            carriers.append({
                "kind": kind,
                "beat": beat or None,
                "index": ((index or None) if kind in (_FC_DIALOGUE, _FC_NARRATION)
                          else None),
                "label": one,
            })
        rows.append(carriers)
    return rows


def _fc_bindings(plan: dict, facts: list):
    """事实 → 载体的统一读数；`None` = 本计划没有可消费的承载机制（旧计划，不判）."""
    rows = _fc_from_view(plan, len(facts))
    if rows is None:
        rows = _fc_from_text(plan, facts)
    if not any(rows):
        return None
    return rows


def _fc_voice_texts(plan: dict) -> dict:
    """计划声音条目 → `{(kind, index): 播出文本}`（交付文本侧的既有单源读数）."""
    from step01_script_gen.plan_feasibility import plan_voice_entries

    out: dict = {}
    try:
        entries = plan_voice_entries(plan)
    except Exception:  # noqa: BLE001  改编块不可消费：只按 plan_refs 引用判交付
        return out
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        kind = str(entry.get("kind") or "")
        try:
            index = int(entry.get("index") or 0)
        except (TypeError, ValueError):
            continue
        text = str(entry.get("text") or "").strip()
        if kind in (_FC_DIALOGUE, _FC_NARRATION) and index and text:
            out[(kind, index)] = text
    return out


def _fc_carrier_shots(carrier: dict, refs_rows: list, voice_texts: dict) -> list:
    """一个载体被哪些承载单位（镜头/hook）交付（只读、确定性）.

    交付判据由强到弱，全部是**既有声明/既有保真键**：
    - 画面 / 文字卡：承载节拍被该镜 `plan_refs.beats` 声明；
    - 声音：`plan_refs.lines` 声明该台词编号，或承载它的节拍被声明，或**播出正文**
      已由该镜 `narration_segment` 按既有保真键承载
      （`_speech_text_carried`：逐字包含 / `voice_text_key` 两级，无相似度）。
    """
    kind = str(carrier.get("kind") or "")
    beat = carrier.get("beat")
    index = carrier.get("index")
    out: list = []
    for shot, (beats, lines) in refs_rows:
        hit = False
        if kind in (_FC_VISUAL, _FC_CARD):
            hit = bool(beat) and beat in beats
        elif kind == _FC_DIALOGUE:
            hit = (bool(index) and index in lines) or (bool(beat) and beat in beats)
            if not hit and index:
                text = voice_texts.get((_FC_DIALOGUE, index), "")
                if text:
                    hit = _speech_text_carried(
                        text, (str(shot.get("narration_segment") or ""),))
        elif kind == _FC_NARRATION:
            hit = bool(beat) and beat in beats
            if not hit and index:
                text = voice_texts.get((_FC_NARRATION, index), "")
                if text:
                    hit = _speech_text_carried(
                        text, (str(shot.get("narration_segment") or ""),))
        if hit:
            out.append(shot)
    return out


def _fc_carrier_text(carrier: dict, shots: list, voice_texts: dict,
                     speech_windows: "dict | None") -> str:
    """只从声明的载体取证；画面、字幕和别的声音不能代替这条声音。"""
    kind, index = carrier["kind"], carrier.get("index")
    if kind == _FC_VISUAL:
        return "；".join(str(s.get(field) or "") for s in shots
                         for field in _FC_VISUAL_TEXT_FIELDS)
    if kind == _FC_CARD:
        return str(carrier.get("text") or "") if shots else ""
    if kind not in (_FC_DIALOGUE, _FC_NARRATION) or not index:
        return ""
    planned = voice_texts.get((kind, index), "")
    if speech_windows is None:
        # 旧旁白由 Step03 按计划生成、按声明承载节拍挂载，不必写在镜内对白字段。
        if kind == _FC_NARRATION:
            return planned if shots else ""
        return planned if planned and any(_speech_text_carried(
            planned, (str(s.get("narration_segment") or ""),)) for s in shots) else ""
    ref = ("D" if kind == _FC_DIALOGUE else "N") + str(index)
    slices = []
    for s in shots:
        segment = str(s.get("narration_segment") or "")
        for window in speech_windows.get(s.get("index"), {}).get("windows") or []:
            part = str(window.get("text") or "")
            if (window.get("voice_ref") == ref and part
                    and (kind == _FC_NARRATION or _speech_text_carried(part, (segment,)))):
                slices.append((window["text_span"][0], part))
    return "".join(part for _, part in sorted(set(slices)))


def _fc_fact_units(fact: str) -> list:
    """事实的判据单位：主张分句 + 「原文证据」分句（归一后的核心里词）.

    归一复用 `plan_feasibility.norm_carrier_text`（去空白与常见标点，其余逐字保留）；
    「有映射」复用既有关键词关系 `shares_terms`（共享 ≥2 个不同二字要素）——
    不引入任何相似度阈值。
    """
    from shared.fact_metadata import split_claim_evidence
    from step01_script_gen.plan_feasibility import (fact_evidence_clauses,
                                                    norm_carrier_text)

    claim, _evidence = split_claim_evidence(fact)
    units: list = []
    for part in re.split(r"[，,；;。]", claim):
        text = norm_carrier_text(part)
        if len(text) >= _FC_MIN_UNIT_CHARS and text not in units:
            units.append(text)
    for text in fact_evidence_clauses(fact):
        if len(text) >= _FC_MIN_UNIT_CHARS and text not in units:
            units.append(text)
    return units


def _fc_fact_uids(plan: dict, n_facts: int) -> list:
    """事实稳定编号（与计划投影同序）：顶层 `fact_uids`（v5）/ `presentation.fact_uids`（v6）."""
    candidates = [plan.get("fact_uids")]
    presentation = plan.get("presentation")
    if isinstance(presentation, dict):
        candidates.append(presentation.get("fact_uids"))
    for value in candidates:
        if (isinstance(value, list) and len(value) == n_facts
                and all(isinstance(x, str) and x for x in value)):
            return [str(x) for x in value]
    return ["F%d" % (i + 1) for i in range(n_facts)]


def _fc_nearest_shot(units: list, beats) -> "dict | None":
    """承载缺失时最可能补上它的镜头：按**已声明节拍**与缺失节拍的距离取最近.

    只从有 `index` 的普通镜头里选（hook 的修复目标编号与事务口径不同，不在这里混用）；
    没有可比较的节拍时退回第一个普通镜头。确定性 tie-break：镜头顺序。
    """
    wanted = [int(b) for b in (beats or ()) if b]
    best = None
    best_key = None
    for pos, shot in enumerate(units):
        if not isinstance(shot, dict) or shot.get("index") is None:
            continue
        declared = _fc_refs(shot)[0]
        if wanted and declared:
            distance = min(abs(b - w) for b in declared for w in wanted)
        else:
            distance = 0 if not wanted else 10 ** 6
        key = (distance, pos)
        if best_key is None or key < best_key:
            best, best_key = shot, key
    return best


def _fc_repair_targets(shot: dict, kinds: set, *, with_ref: bool) -> list:
    """成对修复目标 `(shot_id, field_path)`——只点名该镜**真实存在**的字段."""
    if not isinstance(shot, dict) or shot.get("index") is None:
        return []
    sid = str(shot.get("index"))
    targets: list = []
    if with_ref and isinstance(shot.get("plan_refs"), dict):
        targets.append({"shot_id": sid, "field_path": "plan_refs"})
    fields: list = []
    if kinds & {_FC_DIALOGUE, _FC_NARRATION}:
        fields.extend(_FC_VOICE_REPAIR_FIELDS)
    if kinds & {_FC_VISUAL, _FC_CARD}:
        fields.extend(_FC_VISUAL_REPAIR_FIELDS)
    for field in fields:
        if field in shot:
            targets.append({"shot_id": sid, "field_path": field})
            break
    return targets


def _fc_native_carried_exit(script, carrier, shots, units, speech_windows) -> bool:
    """A narrow visual witness: visible speaker exits carrying the same prop.

    The transition basis only binds the source clause; it cannot substitute for
    projected movement, the owner's visible exit, physical state or speech timing.
    Other kinds of paraphrase retain the original lexical gate.
    """
    from step01_script_gen.director_projection import is_director_projection
    from step01_script_gen.plan_feasibility_parts.evidence_diag import carrier_terms
    from step01_script_gen.plan_feasibility import shares_terms
    from shared.speech_execution import resolve_speech_execution

    if (not is_director_projection(script)
            or not re.fullmatch(r"[0-9a-f]{64}", str(script.get("step01_v2_source_sha256", "")))
            or carrier.get("kind") != _FC_VISUAL or len(units) != 1):
        return False
    fact = units[0]
    if not 6 <= len(fact) <= 24 or not re.search(r"说罢|说完|话毕|言毕|话音刚落", fact):
        return False
    carry = r"提|拎|抱|捧|携|拿|扛|背|握|带"
    exit_motion = r"离去|离开|出门|跨出|走出|退场|离场"
    negative = r"没|未|不|放下|留下|丢下|扔下"
    action_fact = re.fullmatch(
        rf"(?:说罢|说完|话毕|言毕|话音刚落)(?:便|就|随即)?(?:{carry})(?:起|着|了)?"
        r"(.+?)(?:便|就|随即)?(?:走|离去|离开|出门|走出|离场)(?:了)?", fact)
    if not action_fact or re.search(negative, fact):
        return False
    fact_prop = action_fact.group(1)
    windows = speech_windows
    if windows is None:
        windows = resolve_speech_execution(script, plan=script.get("chapter_outline"))["shots"]
    want = carrier_terms(fact)
    for shot in shots:
        changes = (shot.get("director_state_delta") or {}).get("changes")
        transitions = shot.get("spatial_transitions")
        segments = shot.get("motion_segments")
        layouts = shot.get("frame_layouts") or {}
        states = shot.get("frame_prop_states") or {}
        availability = shot.get("director_prop_availability")
        if (not isinstance(changes, list) or not isinstance(transitions, list)
                or not isinstance(segments, list) or not segments
                or not isinstance(availability, list) or not isinstance(layouts.get("ff"), list)
                or not isinstance(layouts.get("lf"), list) or not isinstance(states.get("ff"), list)
                or not isinstance(states.get("lf"), list)):
            continue
        action = segments[-1]
        if not isinstance(action, dict):
            continue
        text = str(action.get("text") or "").split("；", 1)[0]
        match_carry = re.search(carry, text)
        match_exit = re.search(exit_motion, text)
        start, end = action.get("start"), action.get("end")
        if (not match_carry or not match_exit or match_carry.start() >= match_exit.start()
                or re.search(negative, text) or not re.search(r"说罢|说完|话毕|言毕|话音刚落", text)
                or not isinstance(start, (int, float)) or not isinstance(end, (int, float))
                or not isinstance(shot.get("duration_sec"), (int, float))
                or abs(end - shot["duration_sec"]) > 0.05 or end <= start):
            continue
        for tr in transitions:
            if not isinstance(tr, dict) or tr.get("start") != "ff" or tr.get("end") != "lf" or tr.get("to") != "absent":
                continue
            name = tr.get("name")
            basis = str(tr.get("event") or "")
            if (not isinstance(name, str) or not name or name not in basis
                    or re.search(negative, basis)
                    or len(want & carrier_terms(basis)) < max(2, len(want) - 1)):
                continue
            # A pronoun may only refer to the same just-finished visible speaker.
            spoken = [w for w in windows.get(shot.get("index"), {}).get("windows", [])
                      if w.get("voice_delivery") == "spoken"]
            if (not spoken or len({w.get("speaker") for w in spoken}) != 1
                    or spoken[-1].get("speaker") != name
                    or spoken[-1].get("speaker_visibility") != "on_screen"
                    or not isinstance(spoken[-1].get("end_sec"), (int, float))
                    or abs(spoken[-1]["end_sec"] - start) > 0.05):
                continue
            lead = text[:match_carry.start()]
            other_names = {r.get("name") for r in layouts["ff"] if isinstance(r, dict)
                           and r.get("name") and r.get("name") != name}
            if (name not in lead and not re.search(r"他|她", lead)) or any(n in text for n in other_names):
                continue
            first = [r for r in layouts["ff"] if isinstance(r, dict) and r.get("name") == name]
            last = [r for r in layouts["lf"] if isinstance(r, dict) and r.get("name") == name]
            if (len(first) != 1 or len(last) != 1 or first[0].get("on_screen") is not True
                    or last[0].get("on_screen") is not False or last[0].get("presence") != "absent"):
                continue
            for actor in changes:
                if (not isinstance(actor, dict) or actor.get("kind") != "actor_location"
                        or actor.get("frame") != "lf" or actor.get("label") != name
                        or actor.get("after") != {"state": "absent"}):
                    continue
                site = actor.get("before") or {}
                if tr.get("from") != f"{site.get('space_id')}:{site.get('region_id')}":
                    continue
                for prop in changes:
                    if (not isinstance(prop, dict) or prop.get("kind") != "prop_state"
                            or prop.get("frame") != "lf" or prop.get("after") != {"state": "not_present"}
                            or prop.get("before") != {"state": "held", "actor_id": actor.get("id")}
                            or not actor.get("id") or not prop.get("id")):
                        continue
                    pid = prop["id"]
                    held = [r for r in states["ff"] if isinstance(r, dict) and r.get("id") == pid]
                    absent = [r for r in availability if isinstance(r, dict) and r.get("id") == pid and r.get("frame") == "lf"]
                    if (len(held) != 1 or held[0].get("state") != "held" or held[0].get("holder") != name
                            or held[0].get("space_id") != site.get("space_id")
                            or held[0].get("region_id") != site.get("region_id")
                            or len(absent) != 1 or absent[0].get("state") != "not_present"
                            or any(isinstance(r, dict) and r.get("id") == pid for r in states["lf"])):
                        continue
                    appearance = str(held[0].get("appearance") or "")
                    if (fact_prop in appearance and fact_prop in basis
                            and shares_terms(appearance, text[match_carry.start():match_exit.start()], 2)):
                        return True
    return False


def _required_fact_delivery_issues(script: dict) -> list[Issue]:
    """WP3-G3：大纲必达信息交付校验（`plan.required_facts` → 承载镜头 → 载体文本）.

    背景（wp3-gap G3）：计划层声明了每条必达事实由哪条节拍/哪句声音承载，但生成后的
    脚本里没有任何确定性判据回答「这条必达信息到底有没有被某个镜头交付」。轻量计划
    （`planning_acceptance_version=lightweight_plan.v1`）在计划层**不做**内容核验，
    这个缺口因此会一路到达成片；本检测器补上这一段，判据最小、只读、零模型：

    1. **交付（hard `required_fact_not_delivered`）**：事实声明的载体必须被至少一个
       镜头（含 hook）的 `plan_refs`/结构化绑定条目引用，或声音播出正文已按既有保真键
       由某镜承载。整稿无 `plan_refs`（旧稿）或计划整体无承载机制（旧计划）→ `[]`，
       与事件履约契约「整稿未声明 = 无可核 ≠ 被破坏」同口径；某条事实单独缺承载声明
       是计划层 `carrier_fact_missing` 的契约缺口，质量门不重复报。
    2. **载体文本一致性（visual_risk `required_fact_carrier_mismatch`）**：只在所声明
       的载体中找事实要素。声明发声契约时取对应声音的实际窗口文本；画面、字幕和其他
       声音不替代台词。仍使用既有 `shares_terms`，文字卡由计划直接渲染。
    3. 旧稿（无 plan / 无 required_facts）→ `[]`。

    检测器自身异常 = 该章没有被检测（`collect_structured_issues` 记 `CHECK_FAILED`）。
    """
    from shared.fact_metadata import split_claim_evidence
    from step01_script_gen.plan_feasibility import shares_terms

    plan = script.get("chapter_outline") if isinstance(script, dict) else None
    if not isinstance(plan, dict) or not plan:
        return []
    facts = [str(f) for f in (plan.get("required_facts") or []) if str(f).strip()]
    if not facts:
        return []
    units = _fc_units(script)
    refs_rows = [(shot, _fc_refs(shot)) for shot in units
                 if isinstance(shot.get("plan_refs"), dict)]
    if not refs_rows:
        return []
    bindings = _fc_bindings(plan, facts)
    if bindings is None:
        return []
    voice_texts = _fc_voice_texts(plan)
    speech_windows = None
    if any(c.get("kind") in (_FC_DIALOGUE, _FC_NARRATION)
           for carriers in bindings for c in carriers):
        from shared.speech_execution import STATUS_LEGACY, resolve_speech_execution

        speech = resolve_speech_execution(script, plan=plan)
        if speech["status"] != STATUS_LEGACY:
            speech_windows = speech["shots"]
    fact_uids = _fc_fact_uids(plan, len(facts))
    issues: list[Issue] = []
    for pos, fact in enumerate(facts):
        carriers = [c for c in (bindings[pos] if pos < len(bindings) else [])
                    if c.get("kind")]
        if not carriers:
            continue
        claim = split_claim_evidence(fact)[0]
        labels = "、".join(str(c.get("label") or "") for c in carriers)
        delivered: list = []
        per_carrier: list = []
        for carrier in carriers:
            hits = _fc_carrier_shots(carrier, refs_rows, voice_texts)
            per_carrier.append((carrier, hits))
            for shot in hits:
                if shot not in delivered:
                    delivered.append(shot)
        if not delivered:
            missing = [c for c, hits in per_carrier if not hits]
            kinds = {str(c.get("kind") or "") for c in missing}
            nearest = _fc_nearest_shot(units, [c.get("beat") for c in missing])
            targets = _fc_repair_targets(nearest, kinds, with_ref=True)
            shot_id = nearest.get("index") if isinstance(nearest, dict) else None
            issues.append(Issue(
                code="required_fact_not_delivered", severity="hard",
                message=(
                    f"必达信息 F{pos + 1}（{claim[:26]}…）声明的承载 {labels} "
                    "没有被任何镜头的 plan_refs 引用，也没有镜头按既有保真键承载"
                    "对应播出正文——这条必达信息在成片里没有任何交付载体。"
                    "修法：把承载的节拍/声音分配给实际拍摄它的镜头（写进该镜 "
                    "plan_refs），并让该镜画面/正文表达这条信息；确实无法表达时"
                    "须回到规划层调整承载，不得让必达信息静默丢失。"),
                shot_id=shot_id, entity_id=fact_uids[pos],
                field_path="plan_refs",
                evidence=("承载=%s；事实=%s" % (labels, claim[:100]))[:200],
                related_shot_ids=([shot_id] if shot_id is not None else []),
                repair_targets=targets, repairable=bool(targets)))
            continue
        carrier_texts = [_fc_carrier_text(c, hits, voice_texts, speech_windows)
                         for c, hits in per_carrier if hits]
        fact_units = _fc_fact_units(fact)
        if not any(text.strip() for text in carrier_texts) or (
                fact_units and not any(shares_terms(unit, text, 2)
                                       for text in carrier_texts for unit in fact_units)
                and not any(_fc_native_carried_exit(script, c, hits, fact_units, speech_windows)
                            for c, hits in per_carrier if hits)):
            kinds = {str(c.get("kind") or "") for c in carriers}
            primary = next((s for s in delivered if s.get("index") is not None),
                           delivered[0])

            pure_voice = bool(kinds) and not (kinds - {_FC_DIALOGUE, _FC_NARRATION})
            targets = _fc_repair_targets(primary, kinds, with_ref=False)
            field_path = (targets[0]["field_path"] if targets else "motion_desc")
            shot_ids = [s.get("index") for s in delivered
                        if s.get("index") is not None]
            issues.append(Issue(
                code="required_fact_carrier_mismatch", severity="visual_risk",
                message=(
                    f"必达信息 F{pos + 1}（{claim[:26]}…）声明由 {labels} 承载，"
                    f"但交付镜头 {shot_ids} 的指定载体没有充分的画面/播出正文证据。"
                    "修法：让承载镜头的画面描述或实际发声窗口表达这条"
                    "信息，或把承载改指向真正表达它的镜头；语义充分性由语义复核归因。"),
                shot_id=primary.get("index") if isinstance(primary, dict) else None,
                entity_id=fact_uids[pos], field_path=field_path,
                evidence=("承载=%s；交付镜头=%s；实际载体=%s"
                          % (labels, shot_ids, "｜".join(carrier_texts)[:100]))[:200],
                related_shot_ids=shot_ids,
                repair_targets=targets,
                repairable=bool(targets) and not pure_voice))
    return issues


def _s1_positive_number(value) -> bool:
    """数值字段是否为正的有限数（米制尺寸校验用）."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return False
    return number > 0


def _support_registration_issues(script: dict) -> list[Issue]:
    """S1-5：support.id 未登记 / 载具类 scene_objects 缺尺寸 → advisory（不阻断）.

    真实痛点：旧格式章（无 `spatial_contract`）里 59 条 support.id 完全静默，
    到 Step02a 才发现没有注入尺寸；本项以**advisory** 记账，保持旧格式兼容——
    有 `spatial_contract` v1 时未登记 id 已由 `spatial_contract_findings` 报
    hard，此处不重复报。载具尺寸缺失是脚本级提示（不绑定某一镜），`shot_id=None`。
    """
    from shared.spatial_contract import contract_version, frame_entries_of, is_v1

    issues: list[Issue] = []
    if not is_v1(script):
        version = contract_version(script)
        version_label = "未声明（null）" if version is None else repr(version)
        targets = [("hook", script.get("hook"))] if isinstance(script.get("hook"), dict) else []
        targets += [(shot.get("index", i + 1), shot)
                    for i, shot in enumerate(script.get("shots") or [])]
        # Phase 3a（2026-12-07）：**同一根因只记 1 条**。
        #
        # 旧实现按镜逐条 append：一部 25 镜的章因「缺 spatial_contract v1」这**一个**
        # 事实产生 25 条同文 advisory（第 1 章实测 217 条里占 25 条，是最大单一噪音源）。
        # 根因是脚本级而不是镜头级，故聚合为一条、`shot_id=None`（与
        # `scene_object_size_missing` 同口径），镜头集合与 id 集合全部塞进 message/evidence，
        # **不丢定位信息**。本条 `repairable=False`、不进修复轮、不阻断，聚合不改变任何
        # 生成或提交决策。
        hit_shots: list[str] = []
        hit_ids: list[str] = []
        for shot_id, shot in targets:
            if not isinstance(shot, dict):
                continue
            local: list[str] = []
            for _frame_id, entries in frame_entries_of(shot):
                for entry in entries:
                    support = entry.get("support")
                    if not isinstance(support, dict):
                        continue
                    raw_id = support.get("id")
                    support_id = raw_id.strip() if isinstance(raw_id, str) else ""
                    if not support_id or support_id in local:
                        continue
                    local.append(support_id)
            if not local:
                continue
            hit_shots.append(str(shot_id))
            for support_id in local:
                if support_id not in hit_ids:
                    hit_ids.append(support_id)
        if hit_shots:
            shown_shots = ",".join(hit_shots[:10]) + ("…" if len(hit_shots) > 10 else "")
            issues.append(Issue(
                code="support_id_unregistered", severity="advisory",
                message=(
                    f"{len(hit_shots)} 个镜头（{shown_shots}）的 frame_layouts 使用 "
                    f"support.id={'、'.join(hit_ids)}，但 script.spatial_contract 为 "
                    f"{version_label}（不是 v1 登记）——存在 support.id 却没有登记的空间"
                    "实例：Step02a 无法据登记注入载具/空间的真实尺寸锚点，跨镜空间连戏"
                    "也无从校验，只能到出图阶段才发现。修法：在 spatial_contract.spaces "
                    "里登记这些 id（含 scene_object/尺寸、regions、reference），或移除"
                    "未登记的 support.id。旧格式仍可继续运行（本条 advisory 不阻断）。"),
                shot_id=None, field_path="frame_layouts.support.id",
                evidence=f"镜头:{shown_shots}; id:{','.join(hit_ids[:8])}",
                # 显式「无字段级修复目标」→ 定向修复不授权（与 prop_state_anchor
                # 同口径的三态约定：[] 比 None 更明确，避免文案关键词回退把授权面
                # 撑到整块 frame_layouts）。本项 advisory 本就不会进修复轮。
                repair_targets=[], repairable=False))
    scene_objects = script.get("scene_objects")
    if isinstance(scene_objects, dict):
        for name, obj in scene_objects.items():
            if not isinstance(obj, dict):
                continue
            category = str(obj.get("category") or "").strip()
            if not any(marker in category for marker in S1_VEHICLE_CATEGORY_MARKERS):
                continue
            missing = [field for field in ("length_m", "width_m")
                       if not _s1_positive_number(obj.get(field))]
            if not missing:
                continue
            issues.append(Issue(
                code="scene_object_size_missing", severity="advisory",
                message=(
                    f"载具类 scene_objects「{name}」（category={category}）缺 "
                    f"{'、'.join(missing)}——Step02a 的载具尺度锚点无法注入，"
                    "舱内可容人数/船宽等构图约束容易缩水失真。修法：补齐 "
                    "length_m/width_m（米制，可同时补 height_m）；纯提示项，不阻断旧格式。"),
                field_path=f"scene_objects.{name}", evidence=category or name,
                repair_targets=[], repairable=False))
    return issues


# 结构收敛类阻塞码（v6.84，二次审核发现 1）：
# 这两类缺陷**不能**由字段级修复解决——它们要求重新规划镜头切分（把超载段落拆成
# 多个完整子镜、把过短镜头并入相邻剧情）。把它们单独成集，是为了让候选选择与
# 收敛轮能**精确点名**结构问题，而不是混在 29 条 blocking 里被稀释。
STRUCTURAL_SHOT_CODES = ("shot_content_over_cap", "shot_duration_below_min")


def _shot_duration_issues(script: dict) -> list[Issue]:
    """单镜时长硬不变量 → blocking（v6.79，2026-09-20）.

    2026-09-19 审核发现 1：链尾的四个时长写入者（`short_shot_merge` 拉长短镜、
    `motion_time_bounds` 按动作文本扩时长、`duplicate_shot_merge` 求和、
    `duration_budget` 按比例压缩）全部发生在 KF 时间检查（约束序号 8-11）之后，
    使「审计通过的时长」≠「最终时长」。它们已全部降为只报告，缺口由此处补上：

      - **单镜超上限** `min(项目 8s, 模型 cap)` → `hard`
        （链尾 `redguo_standard` 只产生 advisory 且不在 blocking 类别里，
         等于没有强制力——这里是它缺失的强制面）
      - **内容最低需求超上限**（台词念不完 / 动作时段超过 cap）→ `hard`
        v6.79 决定 3：拆镜 pre-pass 已移出生产路径，超 cap 镜头不再被悄悄
        复制成两镜，而是在这里 BLOCK 并进入结构 regen。必须报「需求」而不是
        「当前时长」——`_compute_timecodes` 会把时长夹到 cap，只看最终时长
        永远发现不了内容放不下。
      - **非末镜短于 3.5s** → `visual_risk`
        （末镜由 W6 单独保证 ≥ 4s）

    阈值与 `constraints/short_shot_merge.py` 同源，不另立一套。
    """
    shots = [s for s in (script.get("shots") or []) if isinstance(s, dict)]
    if not shots:
        return []
    try:
        from step01_script_gen.timecode import (
            MAX_SHOT_DURATION, MIN_SHOT_DURATION, NARRATION_FIXED_DURATION,
            _estimate_duration, _extract_motion_duration,
        )
    except Exception:
        MAX_SHOT_DURATION, MIN_SHOT_DURATION, NARRATION_FIXED_DURATION = 15.0, 3.0, 4.0
        _estimate_duration = _extract_motion_duration = None
    try:
        from shared.dialogue import has_dialogue
    except Exception:
        has_dialogue = None
    try:
        from shared.model_caps import active_video_duration_cap
        _model_cap = float(active_video_duration_cap() or 0)
    except Exception:
        _model_cap = 0.0
    try:
        from step01_script_gen.timecode import active_shot_cap as _asc
        shot_cap = _asc()
    except Exception:
        shot_cap = min(float(MAX_SHOT_DURATION), _model_cap) if _model_cap > 0 \
            else float(MAX_SHOT_DURATION)
    issues: list[Issue] = []
    for i, shot in enumerate(shots):
        try:
            dur = float(shot.get("duration_sec") or shot.get("duration") or 0)
        except (TypeError, ValueError):
            continue
        if dur <= 0:
            continue
        if dur > shot_cap + 0.01:
            issues.append(Issue(
                code="shot_duration_over_cap",
                severity="hard",
                message=(
                    f"镜头{shot.get('index')} 时长 {dur:.2f}s 超过单镜上限 {shot_cap:.1f}s"
                    "（项目 8s 与模型 cap 取严）——必须拆镜或精简动作，"
                    "不得依赖链尾约束事后压缩"
                ),
                shot_id=shot.get("index"),
                field_path="duration_sec",
                evidence=f"duration_sec={dur} shot_cap={shot_cap}",
                repairable=False,
            ))
        # 内容最低需求 vs 单镜上限：只在能拿到估时函数时算
        if _estimate_duration is not None:
            narration = str(shot.get("narration_segment") or "")
            motion_min = (_extract_motion_duration(str(shot.get("motion_desc") or "")) or 0.0)
            speech_min = 0.0
            if narration:
                if has_dialogue is not None and has_dialogue(narration):
                    speech_min = _estimate_duration(narration)
                elif has_dialogue is None:
                    speech_min = _estimate_duration(narration)
                else:
                    speech_min = float(NARRATION_FIXED_DURATION)
            need = max(motion_min, speech_min, float(MIN_SHOT_DURATION))
            if need > shot_cap + 0.01:
                issues.append(Issue(
                    code="shot_content_over_cap",
                    severity="hard",
                    message=(
                        f"镜头{shot.get('index')} 内容最低需求 {need:.1f}s 超过单镜上限 "
                        f"{shot_cap:.1f}s（台词估时 {speech_min:.1f}s / 动作时段 "
                        f"{motion_min:.1f}s）——必须拆成多个子镜或精简台词/动作。"
                        "拆镜 pre-pass 已停用，本镜不会被自动拆分"
                    ),
                    shot_id=shot.get("index"),
                    field_path="duration_sec",
                    evidence=f"need={need:.2f} shot_cap={shot_cap}",
                    repairable=False,
                ))
        is_last = (i == len(shots) - 1)
        if not is_last and dur < MIN_SHOT_DURATION_SEC - 0.01:
            issues.append(Issue(
                code="shot_duration_below_min",
                severity="visual_risk",
                message=(
                    f"镜头{shot.get('index')} 时长 {dur:.2f}s 低于 {MIN_SHOT_DURATION_SEC}s 下限"
                    "——需合并到相邻镜或补充 motion_desc/台词，不能靠事后加秒数"
                ),
                shot_id=shot.get("index"),
                field_path="duration_sec",
                evidence=f"duration_sec={dur}",
                repairable=False,
            ))
    return issues


def _text_integrity_issues(script: dict) -> list[Issue]:
    from shared.utils.text import text_integrity_errors
    issues: list[Issue] = []
    targets = [("hook", script.get("hook"))] if isinstance(script.get("hook"), dict) else []
    targets += [(s.get("index", i + 1), s) for i, s in enumerate(script.get("shots") or [])]
    for shot_id, shot in targets:
        if not isinstance(shot, dict):
            continue
        for field_name in ("prompt", "ff_desc", "lf_desc", "motion_desc"):
            text = str(shot.get(field_name) or "")
            for err in text_integrity_errors(text):
                issues.append(Issue(
                    code="text_integrity", severity="visual_risk",
                    message=err, shot_id=shot_id, field_path=field_name,
                    evidence=text[-120:], repairable=False,
                ))
    return issues


#: 2026-11-14 Step C：并入主质量门的脚本级预检判据（与 `tools/script_preflight.py`
#: 共用 `shared/script_preflight.py` 同一实现）。
#: C1/C6 在预检里就是 hard（确定性结构事实）；C4/C5/C7 保持 advisory——它们在
#: R4/R5/R6 实盘零误报，但仍是启发式措辞判据，先以 advisory 进报告；是否升级为
#: blocking 需另做跨内容校准，不在本轮擅自收紧准入。
_PREFLIGHT_GATE_CODES = (
    "layout_presence_gap",
    "duplicate_injection",
    "location_drift",
    "stage_progress_mismatch",
    "image_prompt_leak",
)

#: C6 `duplicate_injection` 的 frame 标签 -> 单字段修复目标。
_DUPLICATE_INJECTION_TARGET_FIELDS = {
    "prompt↔motion_desc": "motion_desc",
    "prompt": "prompt",
    "ff": "ff_desc",
    "lf": "lf_desc",
    "motion": "motion_desc",
}


_EMPTY_DESC_MARKERS = (
    "水面平静", "空无一人", "无一人", "无人", "大门空荡", "空荡", "空空荡荡", "只剩", "空镜",
)
_EXIT_HIDDEN_MARKERS = (
    "隐于门内", "隐入", "退入门内", "退入室内", "退入", "离场", "退场",
    "没入水中", "没入", "潜入水下", "远去", "驶离", "驶远", "消失", "不见",
    "已走", "离开画面", "退出画面",
)
_PERSISTENT_STATE_FAMILIES = (
    ("embedded_weapon", ("插在", "刺入", "钉在", "贯穿", "中刃", "中刀", "中箭")),
    ("restraint", ("捆绑", "绑着", "缚住", "镣铐", "枷锁")),
    ("injury", ("负伤", "血迹", "血污", "暗红", "洇痕")),
)
_PERSISTENT_CLEAR_MARKERS = {
    "embedded_weapon": ("拔出", "拔下", "抽出", "起出", "丢弃", "扔掉", "取下"),
    "restraint": ("解开", "松绑", "斩断", "取下"),
    "injury": ("脱下", "换衣", "换装", "包扎完", "愈合"),
}
_SHOT_TYPE_SUBJECTS = frozenset({
    "空镜", "空镜头", "无人", "无一人", "空无一人", "场景", "环境",
    "全景", "远景", "中景", "近景", "特写", "大特写",
})
_CROWD_ROSTER_WHITELIST = frozenset({
    "群演", "路人", "众人", "群众", "人群", "百姓", "宾客", "家丁", "侍卫",
    "丫鬟", "仆人", "随从", "车夫", "船夫", "官兵", "士兵", "旁人", "无",
}) | _SHOT_TYPE_SUBJECTS
_VALID_TIME_OF_DAY = frozenset({"day", "dusk", "night"})
_TIME_TRANSITION_MARKERS = (
    "入夜", "天黑", "暮色降临", "暮色渐深", "星光初起", "夜色渐浓",
    "夜幕降临", "天明", "次日", "破晓", "黎明",
    "清晨", "黄昏", "日落", "西下", "时辰已过", "转眼", "片刻后入夜",
    "淡入", "淡出", "叠化", "闪黑", "黑场",
)
#: W17.1：自然中文时段过渡的**结构**补充，不再逐词穷举短语。
#: 例：由傍晚做晚餐「推进至夜色」；保留上面的既有标记表以兼容历史稿件。
_TIME_TRANSITION_RE = re.compile(
    r"(?:推进|过渡|转|进入|步入|渐|已)(?:至|入|成|为)?"
    r"(?:夜|夜色|黑夜|夜晚|暮|暮色|黄昏|清晨|黎明|白天|天明)"
)


_NEG_PREFIXES = ("没有", "未曾", "并未", "不曾", "绝不", "没", "未", "勿", "不")


def _has_unnegated_marker(text: str, markers: tuple[str, ...]) -> str | None:
    """在文本中查找未被否定词修饰的标记词；命中返回该词，否则 None."""
    for m in markers:
        pos = text.find(m)
        while pos >= 0:
            head = text[max(0, pos - 5):pos]
            if not any(head.endswith(neg) or neg in head[-4:] for neg in _NEG_PREFIXES):
                return m
            pos = text.find(m, pos + 1)
    return None


_LOCAL_IMMERSE_BODY_PARTS = (
    "上半身", "下半身", "半身", "头部", "头",
    "双手", "手", "双脚", "脚", "双腿", "腿", "手臂", "臂", "指",
)


def _is_local_body_immerse(tail: str, hit: str) -> bool:
    """命中「没入」/「没入水中」时，若前 4 字内紧邻局部身体部位词则视为局部入物（人仍在画内）."""
    if hit not in ("没入", "没入水中"):
        return False
    pos = tail.find("没入")
    while pos >= 0:
        prefix = tail[max(0, pos - 4):pos]
        if any(part in prefix for part in _LOCAL_IMMERSE_BODY_PARTS):
            return True
        pos = tail.find("没入", pos + 2)
    return False


_IN_FRAME_WALK_FOLLOWERS = frozenset({"到", "向", "近", "进", "入", "出", "至", "回", "来"})


def _is_in_frame_walk(tail: str, hit: str) -> bool:
    """命中「已走」时，若后紧跟趋向/位置词（如「已走到门边」）则视为画内走动."""
    if hit != "已走":
        return False
    pos = tail.find("已走")
    while pos >= 0:
        next_idx = pos + 2
        if next_idx < len(tail) and tail[next_idx] in _IN_FRAME_WALK_FOLLOWERS:
            return True
        pos = tail.find("已走", pos + 2)
    return False


def _frame_layout_desc_contradiction_issues(
    shot: dict,
    shot_id,
    *,
    actor_aliases: dict[str, list[str]] | None = None,
) -> list[Issue]:
    """P0-1 / R10.10-O2: frame_layouts ff/lf on_screen 与 ff_desc/lf_desc 空镜/离场语义矛盾硬门."""
    layouts = shot.get("frame_layouts")
    if not isinstance(layouts, dict):
        return []

    def _item_names(item: dict) -> list[str]:
        names: list[str] = []
        canon = str(item.get("name") or "").strip()
        if canon:
            names.append(canon)
        raw_aliases = item.get("aliases")
        if isinstance(raw_aliases, (list, tuple, set)):
            for al in raw_aliases:
                s = str(al or "").strip()
                if len(s) >= 2 and s not in names:
                    names.append(s)
        if isinstance(actor_aliases, dict) and canon:
            for al in (actor_aliases.get(canon) or ()):
                s = str(al or "").strip()
                if len(s) >= 2 and s not in names:
                    names.append(s)
        return names

    issues: list[Issue] = []
    for frame_id in ("ff", "lf"):
        desc = str(shot.get(f"{frame_id}_desc") or "").strip()
        entries = layouts.get(frame_id)
        if not desc or not isinstance(entries, list):
            continue
        onscreen_items = [
            (idx, item) for idx, item in enumerate(entries)
            if isinstance(item, dict) and item.get("on_screen") is not False
        ]
        if not onscreen_items:
            continue
        clauses = _clauses(desc)
        flagged_indices: set[int] = set()
        for idx, item in onscreen_items:
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            for clause in clauses:
                pos = clause.find(name)
                if pos < 0:
                    continue
                tail = clause[pos + len(name):]
                hit = _has_unnegated_marker(tail, _EXIT_HIDDEN_MARKERS)
                if hit and not _is_local_body_immerse(tail, hit) and not _is_in_frame_walk(tail, hit):
                    flagged_indices.add(idx)
                    issues.append(Issue(
                        code="frame_layout_desc_contradiction",
                        severity="hard",
                        message=f"{frame_id}_desc 写明「{name}」已隐退/离场（{clause}），但 frame_layouts.{frame_id}[{idx}].on_screen 仍为 true",
                        shot_id=shot_id,
                        frame_id=frame_id,
                        entity_id=name,
                        field_path=f"frame_layouts.{frame_id}[{idx}].on_screen",
                        evidence=clause,
                        repair_targets=[
                            {"shot_id": str(shot_id), "field_path": f"frame_layouts.{frame_id}[{idx}].on_screen"},
                            {"shot_id": str(shot_id), "field_path": f"frame_layouts.{frame_id}[{idx}].props"},
                        ],
                        repairable=True,
                    ))
                    break
        empty_hit = _has_unnegated_marker(desc, _EMPTY_DESC_MARKERS)
        if empty_hit:
            # 平实环境句（如「水面平静，小舟缓缓前行」）若有明确在船/在场动作（含泛称如「船上人/二人/众人」或具名角色），不算空镜矛盾
            _ambient_only = empty_hit == "水面平静" and any(
                k in desc for k in ("前行", "划", "坐", "立", "卧", "船上", "二人", "众人")
            )
            _visible_back_only = empty_hit == "只剩" and any(
                "只剩" in c
                and any(k in c for k in ("背影", "身影", "人影"))
                and not _has_unnegated_marker(c, _EXIT_HIDDEN_MARKERS)
                and not any(neg in c for neg in ("没有", "无", "不见", "不再"))
                for c in clauses
            )
            active_clauses = [c for c in clauses if not _has_unnegated_marker(c, _EXIT_HIDDEN_MARKERS)]
            onscreen_name_lists = [_item_names(item) for _idx, item in onscreen_items]
            any_named_active = any(
                any(nm in c for nm in nms for c in active_clauses)
                for nms in onscreen_name_lists
                if nms
            )
            _only_left_named_active = empty_hit == "只剩" and any(
                "只剩" in c
                and not _has_unnegated_marker(c, _EXIT_HIDDEN_MARKERS)
                and any(nm in c for nms in onscreen_name_lists for nm in nms)
                for c in clauses
            )
            if not any_named_active and not _ambient_only and not _visible_back_only and not _only_left_named_active:
                for idx, item in onscreen_items:
                    if idx in flagged_indices:
                        continue
                    name = str(item.get("name") or "").strip()
                    issues.append(Issue(
                        code="frame_layout_desc_contradiction",
                        severity="hard",
                        message=f"{frame_id}_desc 为空镜/无人状态（{desc[:60]}），但 frame_layouts.{frame_id}[{idx}]（{name}）仍为 on_screen=true",
                        shot_id=shot_id,
                        frame_id=frame_id,
                        entity_id=name,
                        field_path=f"frame_layouts.{frame_id}[{idx}].on_screen",
                        evidence=desc[:120],
                        repair_targets=[
                            {"shot_id": str(shot_id), "field_path": f"frame_layouts.{frame_id}[{idx}].on_screen"},
                            {"shot_id": str(shot_id), "field_path": f"frame_layouts.{frame_id}[{idx}].props"},
                        ],
                        repairable=True,
                    ))
    return issues


def _clear_persistent_from_text(text: str, active: dict[str, dict[str, tuple[str, object]]]) -> None:
    """按分句精确解除持久状态：绑定角色名、绑定物件名、排除否定词."""
    if not text or not active:
        return
    for clause in _clauses(text):
        mentioned_owners = [n for n in active if n in clause]
        for family, clear_kws in _PERSISTENT_CLEAR_MARKERS.items():
            hit_kw = _has_unnegated_marker(clause, clear_kws)
            if not hit_kw:
                continue
            owners_with_fam = [n for n, fmap in active.items() if family in fmap]
            if not owners_with_fam:
                continue
            for owner in owners_with_fam:
                if mentioned_owners and owner not in mentioned_owners:
                    continue
                orig_tok, _orig_sid = active[owner][family]
                orig_obj = re.split(r"[（(]", str(orig_tok or ""))[0].strip()
                if family == "embedded_weapon" and orig_obj and orig_obj not in clause:
                    # 解除句未提原嵌入式物件（例如「乙拔出木桩」），不误清「短刃」
                    continue
                active[owner].pop(family, None)


def _persistent_state_dropped_issues(script: dict) -> list[Issue]:
    """P0-2: 同场景跨镜持久伤情与嵌入式道具单调继承校验（镜中拔出时 ff 仍须保留）."""
    from step01_script_gen.constraints.world_state import temporal_reset_transition

    shots = [s for s in (script.get("shots") or []) if isinstance(s, dict)]
    if len(shots) < 2:
        return []
    issues: list[Issue] = []
    # active[char_name][family] = (evidence_token, origin_shot_id)
    active: dict[str, dict[str, tuple[str, object]]] = {}
    prev_shot: dict | None = None

    lane_epoch = 0
    from shared.director_timeline import reviewed_illustration_contexts
    try:
        illustration_contexts = reviewed_illustration_contexts(script)
    except ValueError:
        illustration_contexts = {}  # world gate separately rejects invalid binding
    saved_present = None
    for s_idx, shot in enumerate(shots):
        phase = illustration_contexts.get(s_idx + 1)
        if phase == "enter":
            saved_present = (active, prev_shot, lane_epoch)
            active, prev_shot, lane_epoch = {}, None, s_idx
        elif phase == "return" and saved_present is not None:
            active, prev_shot, lane_epoch = saved_present
            saved_present = None
        elif temporal_reset_transition(shot.get("spatial_continuity")):
            lane_epoch = s_idx
        shot_id = shot.get("index", s_idx + 1)
        if prev_shot is not None:
            prev_scene = str(prev_shot.get("scene") or "").strip()
            cur_scene = str(shot.get("scene") or "").strip()
            if prev_scene != cur_scene and not _same_location_family(prev_shot, shot):
                active.clear()

        fl = shot.get("frame_layouts") if isinstance(shot.get("frame_layouts"), dict) else {}
        ff_text = str(shot.get("ff_desc") or "")
        rest_text = " ".join(str(shot.get(k) or "") for k in ("lf_desc", "motion_desc", "prompt"))

        # 首帧仅当 ff_desc 本身明确已解除时才清；镜中（motion_desc/lf_desc）发生拔出时 ff 仍须保留
        _clear_persistent_from_text(ff_text, active)

        for frame_id in ("ff", "lf"):
            if frame_id == "lf":
                _clear_persistent_from_text(rest_text, active)
            if not active or not isinstance(fl, dict):
                continue
            entries = fl.get(frame_id)
            if not isinstance(entries, list):
                continue
            for idx, item in enumerate(entries):
                if not isinstance(item, dict) or item.get("on_screen") is False:
                    continue
                name = str(item.get("name") or "").strip()
                if not name or not active.get(name):
                    continue
                blob = " ".join(
                    [str(x) for x in (item.get("props") or [])]
                    + [str(x) for x in (item.get("states") or [])]
                    + [str(item.get("pose") or "")]
                )
                for family, fam_kws in _PERSISTENT_STATE_FAMILIES:
                    if family not in active[name]:
                        continue
                    if not any(kw in blob for kw in fam_kws):
                        orig_tok, orig_sid = active[name][family]
                        issues.append(Issue(
                            code="persistent_state_dropped",
                            severity="hard",
                            message=f"镜头{shot_id} {frame_id} 中「{name}」丢失来自镜{orig_sid}的持久状态「{orig_tok}」（未拍出解除动作前必须继承）",
                            shot_id=shot_id,
                            frame_id=frame_id,
                            entity_id=name,
                            field_path=f"frame_layouts.{frame_id}[{idx}].props",
                            evidence=f"来自镜{orig_sid}: {orig_tok}",
                            related_shot_ids=[str(orig_sid)],
                            repair_targets=[
                                {"shot_id": str(shot_id), "field_path": f"frame_layouts.{frame_id}[{idx}].props"},
                                {"shot_id": str(shot_id), "field_path": f"frame_layouts.{frame_id}[{idx}].states"},
                            ],
                            repairable=True,
                            repair_group={"origin_shot": str(orig_sid), "kind": family, "state": orig_tok,
                                          "lane_epoch": lane_epoch},
                        ))

        # 登记本镜 lf 新获得的持久状态/嵌入式道具
        lf_entries = fl.get("lf") if isinstance(fl, dict) else None
        if isinstance(lf_entries, list):
            for item in lf_entries:
                if not isinstance(item, dict) or item.get("on_screen") is False:
                    continue
                name = str(item.get("name") or "").strip()
                if not name:
                    continue
                candidates = [str(x) for x in (item.get("props") or []) if x] + [str(x) for x in (item.get("states") or []) if x]
                for cand in candidates:
                    for family, fam_kws in _PERSISTENT_STATE_FAMILIES:
                        if any(kw in cand for kw in fam_kws):
                            active.setdefault(name, {}).setdefault(family, (cand, shot_id))
        prev_shot = shot
    return issues


def _is_anonymous_subject_alias(name: str) -> bool:
    """通用匿名/临时主体称谓（来自既有单一词表，不按作品或人名特判）."""
    from shared.alias_map import CHARACTER_ALIASES, EXTRA_CANONICAL, THREAT_CANONICAL
    from step01_script_gen.prompt_semantic.registry import THREAT_ALIASES, is_threat_name

    value = str(name or "").strip()
    if not value:
        return False
    labels = set(THREAT_ALIASES) | set(CHARACTER_ALIASES) | {
        THREAT_CANONICAL, EXTRA_CANONICAL,
    }
    return value in labels or is_threat_name(value)


def _character_roster_and_subject_issues(script: dict) -> list[Issue]:
    """P0-3: main_subject 禁景别词 & 具名/跨镜配角强制录入顶层 characters."""
    issues: list[Issue] = []
    targets: list[tuple[object, dict]] = []
    if isinstance(script.get("hook"), dict):
        targets.append(("hook", script["hook"]))
    for s_idx, s in enumerate(script.get("shots") or []):
        if isinstance(s, dict):
            targets.append((s.get("index", s_idx + 1), s))

    for sid, shot in targets:
        ms = str(shot.get("main_subject") or "").strip()
        if ms in _SHOT_TYPE_SUBJECTS:
            issues.append(Issue(
                code="main_subject_shot_type_word",
                severity="hard",
                message=f"镜头{sid} main_subject 不得填写景别/空镜状态词「{ms}」（空镜留空或填核心景物名）",
                shot_id=sid,
                field_path="main_subject",
                evidence=ms,
                repair_targets=[{"shot_id": str(sid), "field_path": "main_subject"}],
                repairable=True,
            ))

    chars = script.get("characters")
    if not isinstance(chars, list) or not chars:
        return issues

    canon_map = _build_character_canonical_map(chars)
    roster = set(canon_map.keys())

    excluded = set(_CROWD_ROSTER_WHITELIST) | roster
    scene_objs = script.get("scene_objects") or {}
    if isinstance(scene_objs, dict):
        for obj_name, obj in scene_objs.items():
            if obj_name:
                excluded.add(str(obj_name).strip())
            if isinstance(obj, dict):
                for term in (obj.get("consistent_terms") or []):
                    if term:
                        excluded.add(str(term).strip())

    for p in (script.get("props") or []):
        if isinstance(p, dict):
            for pk in (p.get("id"), p.get("name")):
                if pk:
                    excluded.add(str(pk).strip())
    for sp in ((script.get("spatial_contract") or {}).get("spaces") or []):
        if isinstance(sp, dict):
            for sk in (sp.get("id"), sp.get("name")):
                if sk:
                    excluded.add(str(sk).strip())

    from step01_script_gen.character_identity import _extract_subject_tokens

    all_layout_character_names: set[str] = set()
    for _sid, shot in targets:
        fl = shot.get("frame_layouts")
        if not isinstance(fl, dict):
            continue
        for frame_list in [fl.get("ff"), fl.get("lf")] + list(fl.get("kfs") or []):
            if not isinstance(frame_list, list):
                continue
            for ent in frame_list:
                if isinstance(ent, dict):
                    name = str(ent.get("name") or "").strip()
                    if name and name not in excluded:
                        all_layout_character_names.add(name)

    appearances: dict[str, set[str]] = {}
    first_sid: dict[str, object] = {}
    subject_named: set[str] = set()

    for sid, shot in targets:
        fl = shot.get("frame_layouts")
        shot_names: set[str] = set()
        all_layout_names: set[str] = set()
        if isinstance(fl, dict):
            buckets = [fl.get("ff"), fl.get("lf")] + list(fl.get("kfs") or [])
            for frame_list in buckets:
                if not isinstance(frame_list, list):
                    continue
                for ent in frame_list:
                    if not isinstance(ent, dict):
                        continue
                    name = str(ent.get("name") or "").strip()
                    if name:
                        all_layout_names.add(name)
                        if name not in excluded:
                            shot_names.add(name)
        ms = str(shot.get("main_subject") or "").strip()
        if ms:
            resolved_entities: list[str] = []
            seen_resolved: set[str] = set()
            for tok in _extract_subject_tokens(ms, roster | all_layout_names):
                if tok in roster or tok in all_layout_names:
                    candidates = [tok]
                elif tok not in excluded and _is_anonymous_subject_alias(tok):
                    # Only resolve exact/known registered names from action phrases; never promote
                    # a whole action phrase (e.g. "actor jumps onto deck") as a new entity_id.
                    roster_hits = [
                        n for n in sorted(roster | all_layout_character_names, key=len, reverse=True)
                        if n and n in tok
                    ]
                    if roster_hits:
                        candidates = roster_hits
                    else:
                        from shared.alias_map import CHARACTER_ALIASES, EXTRA_CANONICAL, THREAT_CANONICAL
                        from step01_script_gen.prompt_semantic.registry import THREAT_ALIASES
                        exact_aliases = set(THREAT_ALIASES) | set(CHARACTER_ALIASES) | {
                            THREAT_CANONICAL, EXTRA_CANONICAL,
                        }
                        candidates = [tok] if tok in exact_aliases else []
                else:
                    candidates = [
                        n for n in sorted(roster | all_layout_character_names, key=len, reverse=True)
                        if n and n in tok
                    ]
                for cand in candidates:
                    if cand not in seen_resolved:
                        seen_resolved.add(cand)
                        resolved_entities.append(cand)
            layout_entities = {canon_map.get(name, name) for name in all_layout_names}
            for tok in resolved_entities:
                if tok in shot_names:
                    subject_named.add(tok)
                explicit_entity = (
                    tok in roster
                    or (
                        tok not in excluded
                        and (
                            _is_anonymous_subject_alias(tok)
                            or tok in all_layout_character_names
                        )
                    )
                )
                if explicit_entity and isinstance(fl, dict) and canon_map.get(tok, tok) not in layout_entities:
                    issues.append(Issue(
                        code="frame_layout_subject_missing",
                        severity="hard",
                        message=f"镜头{sid} main_subject 声明主体「{tok}」，但本镜 frame_layouts 中完全缺失该角色",
                        shot_id=sid,
                        entity_id=tok,
                        field_path="frame_layouts.ff",
                        evidence=ms,
                        repair_targets=[
                            {"shot_id": str(sid), "field_path": "frame_layouts.ff"},
                            {"shot_id": str(sid), "field_path": "frame_layouts.lf"},
                        ],
                        repairable=True,
                    ))
        for name in shot_names:
            appearances.setdefault(name, set()).add(str(sid))
            first_sid.setdefault(name, sid)

    for name, sids in appearances.items():
        if len(sids) >= 2 or name in subject_named:
            if name in subject_named and _is_anonymous_subject_alias(name):
                continue
            issues.append(Issue(
                code="character_missing_from_roster",
                severity="hard",
                message=f"角色「{name}」在 frame_layouts 中跨 {len(sids)} 镜出场或为主体角色，但未录入顶层 characters 名册",
                shot_id=first_sid[name],
                entity_id=name,
                field_path="characters",
                evidence=f"出场镜数={len(sids)}",
                repairable=False,
            ))
    return issues


def _time_of_day_issues(script: dict) -> list[Issue]:
    """P0-4: 每镜显式 time_of_day 枚举校验与同场景时段连续性校验."""
    issues: list[Issue] = []
    targets: list[tuple[object, dict]] = []
    if isinstance(script.get("hook"), dict):
        targets.append(("hook", script["hook"]))
    shots = [s for s in (script.get("shots") or []) if isinstance(s, dict)]
    for s_idx, s in enumerate(shots):
        targets.append((s.get("index", s_idx + 1), s))

    has_any_tod = any("time_of_day" in s for _sid, s in targets)
    for sid, shot in targets:
        has_tod = "time_of_day" in shot
        if not has_tod and not has_any_tod:
            continue
        tod = str(shot.get("time_of_day") or "").strip().lower()
        if tod not in _VALID_TIME_OF_DAY:
            issues.append(Issue(
                code="time_of_day_invalid",
                severity="hard",
                message=f"镜头{sid} 缺少或使用了非法 time_of_day={shot.get('time_of_day')!r}（仅允许 day/dusk/night）",
                shot_id=sid,
                field_path="time_of_day",
                evidence=repr(shot.get("time_of_day")),
                repair_targets=[{"shot_id": str(sid), "field_path": "time_of_day"}],
                repairable=True,
            ))

    for i in range(1, len(shots)):
        prev_s = shots[i - 1]
        cur_s = shots[i]
        prev_tod = str(prev_s.get("time_of_day") or "").strip().lower()
        cur_tod = str(cur_s.get("time_of_day") or "").strip().lower()
        if prev_tod not in _VALID_TIME_OF_DAY or cur_tod not in _VALID_TIME_OF_DAY or prev_tod == cur_tod:
            continue
        if "night" not in (prev_tod, cur_tod):
            continue
        prev_scene = str(prev_s.get("scene") or "").strip()
        cur_scene = str(cur_s.get("scene") or "").strip()
        if prev_scene != cur_scene and not _same_location_family(prev_s, cur_s):
            continue
        trans_text = " ".join(str(x or "") for x in (
            prev_s.get("lf_desc"), prev_s.get("clip_transition"),
            cur_s.get("context_bridge"), cur_s.get("ff_desc"), cur_s.get("motion_desc"),
        ))
        if (any(m in trans_text for m in _TIME_TRANSITION_MARKERS)
                or _TIME_TRANSITION_RE.search(trans_text)):
            continue
        prev_sid = prev_s.get("index", i)
        cur_sid = cur_s.get("index", i + 1)
        issues.append(Issue(
            code="time_of_day_jump",
            severity="hard",
            message=f"同场景连续镜头 镜{prev_sid}({prev_tod}) → 镜{cur_sid}({cur_tod}) 发生时段跳变且无明确转场/时间推移词",
            shot_id=cur_sid,
            field_path="time_of_day",
            evidence=f"镜{prev_sid}:{prev_tod} -> 镜{cur_sid}:{cur_tod}",
            related_shot_ids=[str(prev_sid)],
            repair_targets=[
                {"shot_id": str(cur_sid), "field_path": "time_of_day"},
                {"shot_id": str(cur_sid), "field_path": "prompt"},
                {"shot_id": str(prev_sid), "field_path": "time_of_day"},
            ],
            repairable=True,
        ))
    return issues


def _ff_lf_static_layout_issues(shot: dict, shot_id) -> list[Issue]:
    """P1-1: 非空镜首尾帧 frame_layouts 站位/道具全同且 pose 差异极小告警（advisory）."""
    fl = shot.get("frame_layouts")
    if not isinstance(fl, dict):
        return []
    ff_ents = [e for e in (fl.get("ff") or []) if isinstance(e, dict) and e.get("on_screen") is not False]
    lf_ents = [e for e in (fl.get("lf") or []) if isinstance(e, dict) and e.get("on_screen") is not False]
    if not ff_ents or not lf_ents:
        return []
    text = " ".join(str(shot.get(k) or "") for k in ("ff_desc", "lf_desc", "motion_desc"))
    if any(m in text for m in _STATIC_SHOT_MARKERS):
        return []
    ff_map = {str(e.get("name") or "").strip(): e for e in ff_ents if str(e.get("name") or "").strip()}
    lf_map = {str(e.get("name") or "").strip(): e for e in lf_ents if str(e.get("name") or "").strip()}
    if not ff_map or set(ff_map) != set(lf_map):
        return []
    for name, fe in ff_map.items():
        le = lf_map[name]
        if str(fe.get("position") or "").strip() != str(le.get("position") or "").strip():
            return []
        if sorted(str(p) for p in (fe.get("props") or [])) != sorted(str(p) for p in (le.get("props") or [])):
            return []
        fp = str(fe.get("pose") or "").strip()
        lp = str(le.get("pose") or "").strip()
        ratio = difflib.SequenceMatcher(None, fp, lp).ratio() if (fp or lp) else 1.0
        shared_chars = len(set(fp) & set(lp))
        if ratio < 0.55 and not (abs(len(fp) - len(lp)) <= 3 and shared_chars >= 1):
            return []
    return [Issue(
        code="ff_lf_static_layout",
        severity="advisory",
        message=f"镜头{shot_id} 首尾帧在场角色 position/props 完全一致且 pose 差异极小，建议拉大动作或景别差量以利 I2V 运动",
        shot_id=shot_id,
        field_path="frame_layouts.lf",
        evidence=f"roles={sorted(ff_map)}",
        repairable=False,
    )]


def _script_preflight_issues(script: dict) -> list[Issue]:
    """`shared.script_preflight.run()` 的达阈判据 → 主质量门 `Issue`."""
    from shared import script_preflight
    out: list[Issue] = []
    for rec in script_preflight.run(script):
        if not isinstance(rec, dict):
            continue
        code = str(rec.get("code") or "")
        if code not in _PREFLIGHT_GATE_CODES:
            continue
        severity = str(rec.get("severity") or "advisory")
        shot_id = rec.get("shot")
        frame_id = str(rec.get("frame") or "")
        repair_targets = None
        field_path = code
        target_field = _DUPLICATE_INJECTION_TARGET_FIELDS.get(frame_id)
        if code == "duplicate_injection" and shot_id is not None and target_field is not None:
            field_path = target_field
            repair_targets = [{"shot_id": str(shot_id), "field_path": target_field}]
        out.append(Issue(
            code=code, severity=severity,
            message=str(rec.get("message") or ""),
            shot_id=shot_id,
            frame_id=frame_id,
            field_path=field_path,
            repair_targets=repair_targets,
            repairable=severity in ("hard", "visual_risk")))
    return out


def collect_structured_issues(script: dict, blocking_categories: set[str],
                              video_only_categories: set[str],
                              checklist_runner=None) -> tuple[list[Issue], bool, str]:
    """Return (issues, checker_failed, rule_version)."""
    if checklist_runner is None:
        from step01_script_gen.validation import _run_prompt_checklist as checklist_runner
    issues: list[Issue] = []
    checker_failed = False
    try:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            results = checklist_runner(script).get("results", {})
        for category, result in results.items():
            if not isinstance(result, dict):
                continue
            structured = result.get("structured_issues")
            if isinstance(structured, list):
                issues.extend(Issue(**record) for record in structured)
            for msg in ([] if isinstance(structured, list) else list(result.get("issues") or [])):
                sid, related = parse_shot_ref(str(msg))
                issues.append(Issue(category, "hard", str(msg), sid,
                                    related_shot_ids=related, field_path=category,
                                    repairable=True))
            for msg in ([] if isinstance(structured, list) else list(result.get("warnings") or [])):
                sid, related = parse_shot_ref(str(msg))
                if category in video_only_categories:
                    sev = "video_advisory"
                elif category in blocking_categories:
                    sev = "visual_risk"
                else:
                    sev = "advisory"
                issues.append(Issue(category, sev, str(msg), sid,
                                    related_shot_ids=related, field_path=category,
                                    repairable=sev == "visual_risk"))
    except Exception as exc:
        checker_failed = True
        issues.append(Issue("CHECK_FAILED", "hard", f"质量检查器异常: {exc}",
                            repairable=False))
    issues.extend(_text_integrity_issues(script))
    issues.extend(_timeline_issues(script))
    issues.extend(_duration_budget_issues(script))
    issues.extend(_shot_duration_issues(script))
    issues.extend(_persistent_state_dropped_issues(script))
    issues.extend(_character_roster_and_subject_issues(script))
    issues.extend(_time_of_day_issues(script))
    # v6.101：开篇空镜过多——**非阻塞**，但进结构化收集（结构收敛轮据此定位）
    issues.extend(opening_empty_shot_issues(script))
    issues.extend(_split_boundary_issues(script))
    issues.extend(_adjacent_duplicate_issues(script))
    targets = [("hook", script.get("hook"))] if isinstance(script.get("hook"), dict) else []
    targets += [(s.get("index", i + 1), s) for i, s in enumerate(script.get("shots") or [])]
    # R10.10-O2b: reuse _build_character_canonical_map() so collect_structured_issues
    # passes registered aliases / global address_forms into _frame_layout_desc_contradiction_issues.
    _canon_map = _build_character_canonical_map(script.get("characters"))
    _actor_aliases: dict[str, list[str]] = {}
    for _alias, _canon in _canon_map.items():
        if _alias != _canon and len(_alias) >= 2:
            _actor_aliases.setdefault(_canon, []).append(_alias)
    for shot_id, shot in targets:
        if not isinstance(shot, dict):
            continue
        issues.extend(_eye_conflicts(shot, shot_id))
        issues.extend(_action_time_issues(shot, shot_id))
        # WP3（2026-12-10）：动作时间标签倒置/零长度/负值/不可解析（只报不改）。
        issues.extend(_motion_time_label_issues(shot, shot_id))
        issues.extend(_state_order_issues(shot, shot_id))
        issues.extend(_pose_conflicts(shot, shot_id))
        issues.extend(_surface_conflicts(shot, shot_id))
        issues.extend(_onscreen_prop_issues(shot, shot_id))
        issues.extend(_prop_release_owner_issues(shot, shot_id))
        issues.extend(_keyframe_timeline_issues(shot, shot_id))
        # v6.124（用户口径 (a) 窄版）：kf 明确可见的人物缺布局条目 → blocking
        issues.extend(_kf_person_visibility_issues(shot, shot_id))
        # Q07（2026-12-03）：Step01 确定性后置检查增强 S1-1 ~ S1-4（逐镜只读）。
        # 只报不改：命中项经 quality gate 进入修复轮，授权面见 repair_fields。
        issues.extend(_audio_cue_narration_issues(script, shot, shot_id))
        issues.extend(_ff_lf_near_duplicate_issues(shot, shot_id))
        issues.extend(_ff_lf_static_layout_issues(shot, shot_id))
        issues.extend(_frame_layout_desc_contradiction_issues(shot, shot_id, actor_aliases=_actor_aliases))
        issues.extend(_speech_duration_issues(script, shot, shot_id))
        issues.extend(_offscreen_name_leak_issues(script, shot, shot_id))
    # Q07 S1-5：脚本级 advisory（旧格式 support.id 未登记 / 载具缺尺寸），
    # 显式不进 blocking：旧格式兼容项，只提示补登记/补尺寸，不阻断既有流程。
    issues.extend(_support_registration_issues(script))
    # WP3（2026-12-10）：同镜「发声声明 ↔ 出镜名单 ↔ 播出文本」一致性硬门。
    # 判据只在脚本声明 `speech_execution.v1` 时启用（旧稿 legacy 直接空表，保持兼容）；
    # 说话人/文本切片/区间全部复用 `resolve_speech_execution` 的解析结果。
    # 检测器异常 = 该章没有被检测，不能当成「没问题」（与跨字段检测同口径）。
    try:
        issues.extend(_speech_layout_sync_issues(script))
    except Exception as exc:  # noqa: BLE001
        checker_failed = True
        issues.append(Issue(
            "CHECK_FAILED", "hard",
            "同镜发声/出镜一致性检查器异常（该章未被检测，禁止按 PASS 处理）: %s"
            % exc,
            repairable=False))
    # WP3-G3（2026-12-10）：大纲必达信息交付校验（`required_facts` → 承载镜头 → 载体文本）。
    # 只在计划带承载机制时启用（旧计划/旧稿直接空表）；检测器异常 = 该章没有被检测。
    try:
        issues.extend(_required_fact_delivery_issues(script))
    except Exception as exc:  # noqa: BLE001
        checker_failed = True
        issues.append(Issue(
            "CHECK_FAILED", "hard",
            "必达信息交付检查器异常（该章未被检测，禁止按 PASS 处理）: %s" % exc,
            repairable=False))
    # v6.103（2026-09-23 总计划阶段 2）：四类**跨字段**矛盾（在场/持物/帧阶段/
    # 结果动作支撑）。此前只有 model audit 能发现它们，结构化层看不见——于是
    # audit 报 blocking 而确定性层 PASS，两条口径互相矛盾、谁也无法驱动修复。
    # 检测是纯读的（`cross_field_checks` 不改写任何字段），修复走字段授权事务。
    # 局部 import：`cross_field_checks` 反向上依赖本模块的 `Issue`。
    from step01_script_gen.cross_field_checks import cross_field_issues
    _cf_issues, _cf_failures = cross_field_issues(script)
    issues.extend(_cf_issues)
    # S03（跨镜空间契约）：在场/出镜/取景覆盖/空间引用/转移的确定性检查，纯计算。
    # 旧格式脚本（无 spatial_contract）不产生 finding，不推定空间关系已验证。
    from step01_script_gen.constraints.world_state import replay_world_state, spatial_admission_findings
    issues.extend(Issue(**record) for record in spatial_admission_findings(script))
    if any(isinstance(row, dict) and row.get("director_required_handoffs")
           for row in script.get("shots") or ()):
        from step01_v2.handoff_evidence import required_handoff_findings

        issues.extend(Issue(**record) for record in required_handoff_findings(script))
    issues.extend(Issue(**record) for record in replay_world_state(script)["findings"])
    if _cf_failures:
        # 检测器异常 = 该镜头**没有被检测**，不能当成「没问题」（审核 P1-2）。
        checker_failed = True
        issues.append(Issue(
            "CHECK_FAILED", "hard",
            "跨字段检测器异常（该镜头未被检测，禁止按 PASS 处理）: "
            + "; ".join(str(x) for x in _cf_failures[:3]),
            repairable=False))
    # v6.83（二次审核发现 1）：阶段屏障 + 最终时间不变量——两者都必须在**最后一个**
    # 时间写入者之后判定，所以放在这里（gate 收集期即落盘前最终对象）。
    issues.extend(_time_field_audit_issues(script))
    # v6.98（2026-09-22 审核 P0-3）：语义/结构写入与时间写入**同一时点**判定。
    issues.extend(_semantic_write_audit_issues(script))
    issues.extend(final_time_invariant_issues(script))
    # 2026-11-14 Step C：脚本级确定性预检（C1/C4/C5/C6/C7）——与
    # `tools/script_preflight.py` 共用 `shared/script_preflight.py` 同一实现。
    # 检测器异常 = 该脚本没有被检测，不能当成「没问题」（与跨字段检测同口径）。
    try:
        issues.extend(_script_preflight_issues(script))
    except Exception as exc:
        checker_failed = True
        issues.append(Issue(
            "CHECK_FAILED", "hard",
            "脚本级预检异常（禁止按 PASS 处理）: %s" % exc,
            repairable=False))
    # K01（2026-12-04）：中间关键帧规则按消费模式分层门控。
    # 首尾帧主线（`active_kf_gate_mode() == "advisory"`）下 3 个检查器仍照常
    # 执行并落盘 `step01_quality.json`（保留诊断明细），仅在此统一降为 `advisory`，
    # 不计入 `blocking`、不挤占修复轮；`strict` 模式（`VIDEO_MEDIA_POLICY=reference`）
    # 保持原本的 `visual_risk` 硬阻断。
    from shared.video_media_plan import active_kf_gate_mode
    from step01_script_gen.rule_registry import KF_CONSUMPTION_GATED_CODES
    if active_kf_gate_mode() == "advisory":
        for issue in issues:
            if issue.code in KF_CONSUMPTION_GATED_CODES:
                issue.severity = "advisory"
                issue.repairable = False
    # Stable dedupe.
    seen = set()
    out = []
    for issue in issues:
        key = (issue.code, issue.message, str(issue.shot_id), issue.frame_id, issue.entity_id, issue.field_path)
        if key in seen:
            continue
        seen.add(key)
        out.append(issue)
    return out, checker_failed, RULE_VERSION


def is_blocking(issue: Issue) -> bool:
    return issue.severity in ("hard", "visual_risk")


__all__ = ["Issue", "RULE_VERSION", "RULE_IMPLEMENTATION", "RULE_SOURCE_FINGERPRINT", "PROMPT_SOURCE_FINGERPRINT",
    "collect_structured_issues", "is_blocking", "parse_shot_ref", "final_time_invariant_issues", "STRUCTURAL_SHOT_CODES", "is_opening_empty_shot", "opening_empty_shot_issues"]

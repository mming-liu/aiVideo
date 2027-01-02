"""Same-model independent audit for a generated Step01 script.

The audit gets a fresh context and must return structured, evidence-based
issues.  Its findings are advisory inputs to targeted repair; deterministic
checks remain the final authority.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field

from _text_gen import TextGenerationRequest, create_service

#: 一次审计调用**最小可用时长**（v6.152 / A1 边界，2026-09-29 复核）：实测成功的单次
#: 审计耗时 74–144s（约 20 次调用样本），明显低于此值的请求基本注定超时，发出去只会
#: 挤占提交收尾余量。可用 `AUDIT_MIN_USEFUL_SEC` 覆盖。
AUDIT_MIN_USEFUL_SEC_DEFAULT = 60
from step01_script_gen.quality_issues import Issue


AUDIT_SCHEMA = {
    "name": "script_audit",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {
            "issues": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "code": {"type": "string"},
                        "severity": {"type": "string", "enum": ["blocking", "warning", "info"]},
                        # v6.120：记法**显式钉死在 schema 里**（配上
                        # `_AUDIT_RULES_TEMPLATE` 的 repair_targets 段）。此前两处
                        # `shot_id` 都没有格式说明，而规则里的举例写的是 `shot5`——
                        # 同一份提示词下模型会随机选一种读法（2026-09-25 实测：
                        # 第 1 轮 `"5"`、第 2 轮 `"shot5"`，temperature=0.0）。
                        "shot_id": {
                            "type": "string",
                            "description": ("该镜在上文分镜里的 index 裸数字，如 \"5\"；"
                                            "钩子写 \"0\""),
                        },
                        "frame_id": {"type": "string"},
                        "entity_id": {"type": "string"},
                        "field_path": {"type": "string"},
                        "evidence": {"type": "string"},
                        "impact": {"type": "string"},
                        "minimal_fix": {"type": "string"},
                        "stage": {"type": "string", "enum": ["pre", "process", "result"]},
                        # v6.119：**成对修复目标**——「哪个镜头改哪个字段」。
                        # 授权只看这里；上面的 shot_id/field_path 只用于问题定位。
                        "repair_targets": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "shot_id": {
                                        "type": "string",
                                        "description": ("该镜在上文分镜里的 index 裸数字，"
                                                        "如 \"5\"；钩子写 \"0\""),
                                    },
                                    # v6.121：**成对目标**这才是授权来源，形状必须钉死。
                                    # 2026-09-25 14:52 实测：模型写
                                    # `frame_layouts.kfs[1].props` / `[2].props`（漏人物
                                    # 下标）→ 整条 blocking 作废 → 提交点 BLOCK。
                                    # 真实结构是「关键帧列表 → 人物列表」两层，且 kf2
                                    # 确实有 2 个出镜人物 → 系统不替它猜是谁。
                                    "field_path": {
                                        "type": "string",
                                        "description": (
                                            "要修改的字段 / 落点。布局路径按下列形状写、"
                                            "下标一层都不能省：ff/lf 是人物列表一层"
                                            "（frame_layouts.ff[0].pose）；kfs 是"
                                            "关键帧→人物两层，两个下标都要写"
                                            "（frame_layouts.kfs[2][0].props）。"
                                            "**要增删人物条目时写「帧的人物列表」"
                                            "本身**：frame_layouts.ff / frame_layouts.lf / "
                                            "frame_layouts.kfs[关键帧下标]。"
                                            "写 frame_layouts.kfs[2].props 这类漏人物"
                                            "下标的形状会让该条目标被剔除（问题本身仍保留为 blocking，但这一轮拿不到修复授权）。"),
                                    },
                                },
                                "required": ["shot_id", "field_path"],
                                "additionalProperties": False,
                            },
                        },
                    },
                    "required": ["code", "severity", "shot_id", "frame_id", "entity_id",
                                 "field_path", "evidence", "impact", "minimal_fix",
                                 "repair_targets"],
                    "additionalProperties": False,
                },
            },
            # §14 P2（2026-10-03）**窄协议：身份关系声明**。
            #
            # 为什么必须加：`LAYOUT_SPURIOUS_ENTITY` 这类问题说「某称谓与某已在场人物
            # 是重复实体，删掉」，但契约里**没有任何字段**能表达那条关系——代码只剩
            # 「照做」或「猜」两条路。实测（批次 20261003T182636-d26992-001-564d9b
            # ch2）：模型照做删对了，`group_actor_continuity` 又按文本加了回来，
            # 整轮被记成「模型没修好」（`no_target_resolved`）→ BLOCK。
            #
            # 语义（**只管一件事**）：声明「这个称谓指的是那个已在场人物」。
            #   · 不是角色名册，不是新人物，不参与人物数/肖像/参考图任何统计；
            #   · `identifier` 必须**已经**在本稿 `characters` 里；
            #   · 不声明 ⇒ 身份关系**未知**（既不能据此删条目，也不能据此判「是另一
            #     个人」）；**默认空表**，旧响应缺这个键一律按「未声明」读。
            # 不放进顶层 `required`：旧响应缺它必须仍然合法（兼容读法在
            # `_normalize_character_aliases`）。
            "characters": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "identifier": {
                            "type": "string",
                            "description": ("本稿 `characters` 里**已存在**的角色 "
                                            "identifier（逐字照抄，不要新造）"),
                        },
                        "aliases": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": ("指向该同一实体的**表层称谓**（如布局条目里"
                                            "写的「小厮」）。只写你**有证据**的那些；"
                                            "给不出证据就不要写这条。"),
                        },
                        "evidence": {
                            "type": "string",
                            "description": "原文或帧内证据（为什么这两个写法是同一实体）",
                        },
                    },
                    "required": ["identifier", "aliases"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["issues"],
        "additionalProperties": False,
    },
}


# JSON-object transports do not receive AUDIT_SCHEMA. Put a copyable shape
# after the evidence and rules, without replacing the fail-closed parser.
_AUDIT_OUTPUT_CONTRACT_TAIL = (
    '只返回一个 JSON 对象。示例只示格式，不复制内容；确无问题返回 {"issues":[]}。\n'
    '每条问题写齐示例键；severity 只能是 blocking、warning、info 之一，'
    '不得省略、为 null 或写到 impact。\n'
    '{"issues":[{"severity":"blocking","code":"FACT_MISSING","shot_id":"1","frame_id":"lf",'
    '"stage":"result","entity_id":"","field_path":"lf_desc","evidence":"证据片段",'
    '"impact":"对观众的影响","minimal_fix":"最小修法",'
    '"repair_targets":[{"shot_id":"1","field_path":"lf_desc"}]}]}'
)


_AUDIT_SYSTEM = """你是独立分镜审查员。不要证明脚本优秀，只找可验证的问题。
**只输出 JSON**（严格遵守给定 schema：不要 markdown 报告、不要标题、不要项目符号列表、不要在 JSON 之外写任何说明）。
先逐镜扫描全章，再统一输出问题，避免修复一处后才发现下一处。优先报告所有确定影响剧情或可执行性的 blocking，再报告 warning/info；总数最多 20 条，数量不足时舍弃 warning/info。每条 evidence/impact/minimal_fix 尽量控制在 80 字以内。每个问题必须给出镜头、字段、证据和最小修复建议。程序检查是最终权威。
逐镜检查明显错词、连续重复词句、截断文本和跨字段状态矛盾；相同缺陷出现在多个镜头时逐镜给出字段与证据。
证据字段契约：文本问题的 evidence 必须是 field_path 所指字段中逐字连续出现的缺陷片段（保持原始文字和标点，不加引号外壳、字段名前缀或解释；不要用省略号拼接）。解释、正确对照与原因放进 impact，修法放进 minimal_fix。程序用该片段在修前/修后字段中的存在性区分是否真的修掉问题；把“prompt 写着……因此有问题”整句当 evidence 会使这条证据无法用于验收。跨字段矛盾引用被点名待修字段里的问题片段，在 impact 说明另一侧依据。缺失项或非文本关系没有可引用片段时，如实说明缺失，不伪造逐字证据。

帧职责边界（必须遵守）：
- frame_id=ff：只审「动作开始前的准备态」。不得要求 ff 已经完成 motion_desc 中的过程动作或 lf_desc 中的结果动作。
- frame_id=kfN：只审该关键帧应呈现的中间过程态。 编号从 0 开始：kf0 对应 keyframes[0] / kfs[0]，kf1 对应 keyframes[1] / kfs[1]。field_path、repair_targets 和 minimal_fix 引用关键帧时都按此编号，不加 1。
- frame_id=lf：只审动作结束后的结果态。
- 如果后续动作缺失，field_path 应指向 motion_desc 或对应 kf/lf，不得要求把它补进 ff。
- severity 必须填写 blocking/warning/info；impact 只写影响，不要把 blocking/warning 写进 impact。
- 可选 stage 必须填写 pre/process/result，与 frame_id 职责一致。
- 合法的场景转换、时间跳跃与常规过程省略不算缺陷。报「信息缺失」必须说明观众缺少哪一项必要信息、已有前文为何不足；报「状态矛盾」必须先核对时间关系与状态变化依据。
"""

_VERIFY_ONLY_AUDIT_SYSTEM = """你是分镜验修审核员（VERIFICATION_ONLY 窄化验修模式）。不要全章重审、不要挑措辞/节奏/次要微瑕。
**只输出 JSON**（严格遵守给定 schema：不要 markdown 报告、不要标题、不要项目符号列表、不要在 JSON 之外写任何说明）。
本轮**只做两件事**：
1. 对照 `# 本轮待核销阻塞清单（pending_issues）` 逐条判定是否已真正解决：只有原问题**仍未解决**时才继续输出；已解决的条目不要再输出；
2. 仅当本次对 `changed_shots` 的修改**直接引入了 Tier-1 致命穿帮**（DEAD_CHARACTER_PRESENT / DEAD_CHARACTER_ON_SCREEN / PREMATURE_CHARACTER_APPEARANCE / EXITED_CHARACTER_PRESENT / CHARACTER_IDENTITY_CONFLICT / SUBJECT_DISAPPEAR / SUBJECT_MISSING_FROM_LAYOUT / FACT_MISSING / DURATION_OVER_LIMIT / PROP_CONTINUITY / PROMPT_INCOMPLETE / FRAME_LAYOUT_MISSING）时，才报告新条目。
**严禁**对未改动镜头（含相邻只读摘要镜）翻案，**严禁**把旧 warning/advisory 升级为 blocking，**严禁**新挑任何 Tier-2 措辞、节奏或时序微瑕。若 `pending_issues` 已全部解决且改动镜头未引入新 Tier-1 致命穿帮，直接返回 {"issues": []}。
输出字段契约：每条 issue 必填 `code`（不带 `model_audit_` 前缀的裸大写码，如 `DEAD_CHARACTER_ON_SCREEN`）、`severity`、`shot_id`（裸数字字符串，钩子填 `"0"`）、`frame_id`、`entity_id`、`field_path`、`evidence`（只保留 `field_path` 内逐字连续片段）、`impact`、`minimal_fix`、`repair_targets`（成对 `{shot_id, field_path}` 列表）；不要用 `message` 代替 `impact` 与 `minimal_fix`。
"""


# 送给审计的镜头字段（v6.114）：**审查规则要求逐镜检查错词/重复/截断**，而这里
# 此前没有 `prompt` —— 模型看不到该字段却被告知要审它（提示与输入范围不一致）。
# 本表同时进 `audit_prompt_version()`：改输入范围 = 换审计对象，旧结论必须失效。
_COMPACT_SHOT_FIELDS: tuple = (
    "index", "duration_sec", "main_subject", "ff_desc", "lf_desc",
    "motion_desc", "prompt", "narration_segment", "frame_layouts", "keyframes",
    # S02（2026-11-11）：衔接上下文。审计规则要求判断「动作是否缺失 / 跨镜状态是否
    # 矛盾 / 转场是否成立」，而这三类判断的依据恰好是这四个字段——此前它们**不在**
    # 送审范围里：模型只能从 ff/lf 文字里猜时间关系，于是把合法的场景转换与时间省略
    # 判成断裂，又看不见 `clip_transition` 已声明的转场。缺失字段按未知处理（渲染为
    # null），不得据此推断时间关系。
    "scene", "location", "clip_transition", "context_bridge",
    # 计划声明只能定位承载镜；覆盖、道具与空间事件才是验证画面兑现的输入。
    "plan_refs", "frame_coverage", "frame_assets", "frame_prop_states",
    "spatial_continuity", "spatial_transitions",
    "shot_scale", "camera_movement", "visual_pair_contract",
    "subtitle", "speech", "dialogue_windows", "narration_windows",
)


_OPTIONAL_DIRECTOR_FIELDS = ("director_prop_availability", "director_state_delta", "director_vehicle_locations",
                             "director_frame_views", "director_handoffs", "director_required_handoffs")
_DIRECTOR_VERIFY_PROJECTION_RULE = (
    "验修以本轮提交的镜头投影为准：旧 pending_issues 及其路径、数组下标、值仅是历史线索。"
    "引用新的当前镜头时，先按实体 ID 和帧号复核实际字段及字段值；"
    "无定位道具表可能已不再有该实体，应核对同帧道具状态表。不要把已不存在的旧值当现有证据。"
    "真正的缺失、未见所需动作或仍未解决的问题应照常报告，明确引用当前存在的反证，明明是缺项时不得伪造值。"
)
_DIRECTOR_UNVOICED_FOCUS = "有发言描述但本镜没有对白轨，结合相邻镜头核实具体内容是否传达。涉及镜号 {}。"
_DIRECTOR_AUDIENCE_RULE = (
    "逐项核对节拍的信息目的和必达事实，包括纯画面和画面与声音共同承载的情况。"
    "原文证据、动作描述中提及的命令、谎言、意图等不等于观众听见的台词。"
    "把具体言语内容与实际发声文本、说话人及相邻镜头的可观察结果对照，"
    "逐条按事实播出对照核查主体、受事、否定、条件、时间和因果。问句不能替代他人回答；"
    "手势不能单独证明回答的内容；行动结果不能单独证明借口或指令。画面写了开口也不能证明具体话语。"
    "同镜有对白仍要逐人核对首帧、动作、尾帧中的开口。回答者的声音不能代替提问者的问话。"
    "同框、聆听或明确不发声的反应不需要台词，跨镜发声按窗口合看。"
    "逐一对比实际发声人和已播出的分句，联合相邻镜头确能表达的保留。若缺失必要信息，"
    "用 blocking FACT_MISSING 标明事实编号、缺失分句、对应镜和证据，不能靠给视觉描述补台词消除。"
)
_DIRECTOR_STATE_RULE = (
    "有 director_state_delta 时，逐镜把 ff_desc、motion_desc、keyframes、lf_desc 和该状态变化清单并列核对。"
    "status=unchanged 明确表示账本无状态变化，不代表文案没有动作。"
    "已完成的必要位移、持有转移、放置等若只写在文案中但账本无对应事件，"
    "结合前后帧、原文和账本核证：道具归属或去向冲突用 PROP_CONTINUITY；画面必需的主体与布局不相容用 SUBJECT_MISSING_FROM_LAYOUT；"
    "无法兑现必要因果或行动结果用 FACT_MISSING。只在证据成立时给 severity=blocking，次要走位问题仍是提示。"
    "指出实体、发生帧及送审中的证据字段；修复建议指向源 IR 帧事件，不得覆写派生摘要来掩盖矛盾。"
    "区分真正离场、暂时不入画和随载具移动：明示离场才改变人物在场状态；"
    "车身在外部移动不把仍在车内的角色写到道路，也不代表外景能看见车内座位。"
    "不要把未完成意图、合法画外、只改姿态、机位切换或闪回独立初态当成必有状态变化；"
    "有 spatial_continuity.director_timeline_context 时，habitual_illustration 是原文惯常情形的独立示意，"
    "不等于当前事件或特定历史回忆；核对整段 enter/inside/return 与真实当前状态恢复，不用示意状态污染当前账本。"
    "有已审核切换后的明确位置时，仍核对原文是否要求实际移动或入场动作，不因人物首次入画而虚构入场。"
    "列表是支撑合同比较，不是观众已经看见或听见的证据。"
)


_DIRECTOR_PROP_IDENTITY_RULE = (
    "在提交和跨章交接前核实同一件实物的连续 ID。相邻账本中一个 ID 被放下、另一个 ID 从同一位置拿起，"
    "仅是待核对证据，不是同一物件的证明。结合原文、节拍和实际动作；"
    "若原文确认同一物件因泛称、专名揭晓或换持有人被拆成两个 ID，报告 blocking PROP_CONTINUITY，"
    "指出放置与拾取两镜、两个 ID 及原文证据，修复针对源 IR，不改派生状态；"
    "若原文支持并存的独立物件，不报错。标签中的前任持有人或来源不证明该人物入画。"
    "前章已经继承的物件必须保留其实际身份，不能为了换持有人创建副本。"
)


def _uses_director_audit(script: dict) -> bool:
    from step01_script_gen.director_projection import is_director_projection

    return is_director_projection(script)


_COMPACT_JSON_SEPARATORS = (",", ":")
_EXPLICIT_NULL_SHOT_FIELDS = frozenset({"scene", "clip_transition", "context_bridge"})
_COMPACT_SERIALIZATION_VERSION = "lossless_v1"


def _dump_compact_json(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=_COMPACT_JSON_SEPARATORS)


def _is_empty_audit_value(value) -> bool:
    return value is None or value == "" or value == [] or value == {}


def _compact_audit_shot(shot: dict, *, director: bool = True) -> dict:
    out = {}
    for key in _COMPACT_SHOT_FIELDS:
        val = shot.get(key)
        if key in _EXPLICIT_NULL_SHOT_FIELDS:
            out[key] = val
        elif not _is_empty_audit_value(val):
            out[key] = val
    if director:
        for key in _OPTIONAL_DIRECTOR_FIELDS:
            if key in shot and not _is_empty_audit_value(shot[key]):
                out[key] = shot[key]
    return out


def _audit_spatial_registry(script: dict) -> dict:
    registry = {key: script[key] for key in ("spatial_contract", "scene_objects", "director_source_placement_review")
                if isinstance(script.get(key), dict)}
    # A repaired reference is not reviewable without its physical instance.
    # Reuse the shared-register scope guard; name-only legacy lists are not a binding.
    props = script.get("props")
    if isinstance(props, list) and (typed := [p for p in props if isinstance(p, dict)]):
        registry["props"] = typed
    return registry


def _compact_script(script: dict) -> dict:
    shots = []
    director = _uses_director_audit(script)
    for s in script.get("shots") or []:
        if not isinstance(s, dict):
            continue
        shots.append(_compact_audit_shot(s, director=director))
    def _num(value):
        try:
            return round(float(value or 0), 2)
        except (TypeError, ValueError):
            return 0.0

    body = round(sum(_num(s.get("duration_sec") or s.get("duration")) for s in shots), 2)
    raw_hook = script.get("hook")
    hook = raw_hook if isinstance(raw_hook, dict) else None
    hook_duration = _num(hook.get("duration_sec") or hook.get("duration")) if hook else 0.0
    compact_hook = _compact_audit_shot(hook, director=director) if hook is not None else raw_hook
    return {"hook": compact_hook, "shots": shots,
            **_audit_spatial_registry(script),
            # total = 正片 + 钩子（时间轴事实）；上限只作用于 body_duration。
            "total_duration": script.get("total_duration"),
            "body_duration": body,
            "hook_duration": hook_duration}


# 审计调用的固定参数（总计划 §1.3：模型、温度与 prompt 版本都要写进 audit 元数据）
AUDIT_TEMPERATURE = 0.0

# ---- 审计专用文本通道（方案 A，2026-09-25）----------------------------------
# 背景：`TEXT_PROVIDER=agent_plan` 时 `AgentPlanTextService._build_payload()` 把
# `json_schema` 降级成 `response_format={"type":"json_object"}`（schema 内容整体丢弃）。
# 实测 2026-09-24 21:54:41 那次审计：HTTP 200、`finish_reason=stop`、
# `completion_tokens=3432`（**未截断**），正文却是 Markdown 报告（`# 分镜审查报告`…）
# → 解析器找不到 JSON → `parse_failed` → 提交点「调用失败 != 0 issue」直接 BLOCK。
# 因此把**最终审计**单独路由到支持 strict `json_schema` 的原生 DeepSeek；
# 不动全局 `TEXT_PROVIDER`（生成/修复/提取仍在原通道）。
#
# 未设置 `AUDIT_TEXT_PROVIDER` → `(None, None)` = 完全沿用现状（零行为变化）。
AUDIT_PROVIDER_ENV = "AUDIT_TEXT_PROVIDER"
AUDIT_MODEL_ENV = "AUDIT_TEXT_MODEL"


def resolve_audit_channel() -> tuple:
    """审计专用通道 `(provider, model)`；未配置时返回 `(None, None)`.

    **通道与模型 ID 必须一起换**：调用方传来的模型名来自 `SCRIPT_CANDIDATE_MODELS`，
    那是 **plan 通道**的名字（如 `deepseek-v4.1-flash`），而原生 DeepSeek 的 Responses
    API 只接受 `deepseek-flash` / `deepseek-v4-pro`（官方 create-response 文档，
    2026-09-25 核对）。只换 provider 而沿用旧模型名，请求会被直接拒。

    设了通道却缺模型名 → **显式抛错**：静默沿用调用方的 plan 通道模型名，等于把 400
    留到跑批时才暴露（宁可显式失败，不可静默降级）。

    解析实现已收敛到单一来源 `shared.text_channel.resolve_channel`（定向修复的通道
    覆盖用同一份语义，2026-09-28）。
    """
    from shared.text_channel import resolve_channel
    return resolve_channel(
        AUDIT_PROVIDER_ENV, AUDIT_MODEL_ENV,
        hint="原生 DeepSeek 只认 deepseek-flash / deepseek-v4-pro。")


_DIRECTOR_EXIT_CONDITION_RULE = (
    '仅对 Director 的单镜单帧、单一人物、且唯一缺陷是缺少物理离场事件的 '
    'FACT_MISSING / STATE_CHAIN_CONFLICT，可加 closure_condition="actor_exit"。'
    '用 frame_id、entity_id（frame_layouts 内人物全名）精确定位；repair_targets 用该人现存的结构化帧字段。'
    '若还需证明观众看到或听到重要事实，不得用该条件替代对事实的复审。'
)


_DIRECTOR_PLACEMENT_CONDITION_RULE = (
    '仅当 PROP_CONTINUITY 的唯一缺陷是单一指定道具没有处于明确放置位置，'
    '可用 closure_condition={version:1,kind:"prop_placement",expected:{space_id,region_id},watch_frames:["ff","kf0","lf"]}。'
    '目标空间和区域必须来自原文或已冻结的计划及当前空间登记；entity_id 用道具 ID。'
    'watch_frames 必须与该镜 repair_targets 指定的全部账本帧一致且包含问题所在帧。'
    '涉及动作过程、接触、可见性或观众理解的阻断不能用位置终态代替。'
    '仅当 PROP_CONTINUITY 的唯一缺陷是视觉动作与已正确的持物账本矛盾、且应该纠正文字而非物理状态时，'
    '可用 closure_condition={version:1,kind:"prop_action_visual_reaudited",expected:{action_actor,holder,prop_ids,forbidden_excerpts},watch_frames:["ff","lf"]}。'
    'action_actor 为实际错误动作执行者全名，holder 为真实账本道具持有人全名，prop_ids 为精确持物ID；'
    'forbidden_excerpts 逐字列出旧视觉稿错误动作短句并包含 evidence，repair_targets 必须精确覆盖全部旧错误视觉字段。'
    '真实独立复核同义错误和全部物理账本，不得将错误置物、佩戴或持有人变化用此条件遮盖。'
    '单镜同一道具仅缺少实际佩戴关系、原文确定佩戴者时，'
    '用 closure_condition={version:1,kind:"prop_worn",expected:{worn_by:"角色全名"},watch_frames:["ff","kf0","lf"]}。'
    '必须引用 frame_prop_states 的精确道具 ID/帧账本字段作为修复目标，不能仅修描述。'
    'watch_frames 连续期间禁止脱落或换佩戴人；需要取下/遗失动作、跨镜事实或观众理解时仍须完整复核。'
)


def _director_audit_schema():
    from copy import deepcopy

    from step01_script_gen.director_closure import DIRECTOR_CLOSURE_SCHEMA

    schema = deepcopy(AUDIT_SCHEMA)
    schema["schema"]["properties"]["issues"]["items"]["properties"]["closure_condition"] = deepcopy(
        DIRECTOR_CLOSURE_SCHEMA)
    return schema


def audit_prompt_version(*, director: bool = False) -> str:
    """审计提示词版本独立标记送审提示和输出契约，供审计复用判定与诊断使用。

    只覆盖**提示词与输出契约**；调用参数（温度/超时/token 上限）用元数据里的
    显式字段记录，不混进版本哈希。
    """
    import hashlib
    import json as _json
    blob = _json.dumps(
        {"system": _AUDIT_SYSTEM, "schema": AUDIT_SCHEMA,
         "output_contract_tail": _AUDIT_OUTPUT_CONTRACT_TAIL,
         # v6.114（审核）：四条来源都要覆盖，否则「只改其中一条」时旧审计仍被复用：
         #   system prompt / 输出 schema / build_audit_prompt 的审查规则 / 送审字段范围
         "rules": _AUDIT_RULES_TEMPLATE, "compact_fields": list(_COMPACT_SHOT_FIELDS),
         **({"optional_director_fields": list(_OPTIONAL_DIRECTOR_FIELDS),
         "director_state_rule": _DIRECTOR_STATE_RULE,
         "director_prop_identity_rule": _DIRECTOR_PROP_IDENTITY_RULE,
         "director_audience_rule": _DIRECTOR_AUDIENCE_RULE,
         "director_unvoiced_focus": _DIRECTOR_UNVOICED_FOCUS,
         "director_verify_projection_rule": _DIRECTOR_VERIFY_PROJECTION_RULE,
         "director_exit_condition_rule": _DIRECTOR_EXIT_CONDITION_RULE,
         "director_placement_condition_rule": _DIRECTOR_PLACEMENT_CONDITION_RULE,
         "director_schema": _director_audit_schema()} if director else {}),
         # 送审顶层键也是审查对象的一部分（2026-10-28：新增 body_duration /
         # hook_duration——时长口径变了，旧结论不得复用）。
         "payload_keys": ["hook", "shots", "total_duration", "body_duration", "hook_duration"],
         # 2026-12-07（P1）：送审的 **plan 视图**也变了（剔除核验/版本日志），
         # 旧审计的输入范围与现在不同 ⇒ 不得复用。
         "plan_excluded_keys": list(_PLAN_AUDIT_EXCLUDED_KEYS),
         # 2026-10-28（M05）：规则里的时长数字来自生效配置；换一组时长带
         # ⇒ 送审规则变了 ⇒ 旧结论必须失效（不能只改 build_audit_prompt 的渲染）。
         "duration_rule_values": _audit_duration_rule_values()},
        ensure_ascii=False, sort_keys=True)
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:12]


# 审查规则的**静态模板**（v6.114）：抽成常量是为了让 `audit_prompt_version()` 能
# 覆盖它——此前版本哈希只含 system prompt 与 schema，**只改这里的规则时旧审计
# 仍会被复用**。
_AUDIT_RULES_TEMPLATE = """# 审查规则
重点检查（先核剧情，再核单帧）：
1. 看原文确定后续决定依赖的答复、动机、指令或动作结果，不从 `required_facts` 倒推；
2. 不读规划解释，按成稿播放顺序核对观众是否真能听到或看出这些信息，再用规划定位缺口；
3. 首帧→动作→关键帧→尾帧是否成立；
4. 哪些镜头重复表达同一信息；
5. **2 人站位语义**：2 人同侧（均在画左或均在画右）且无纵深时，若属于**2 人争吵/对峙/博弈或非亲密同性同席排同侧无纵深**，须判 `visual_risk`（`severity="blocking"`）并给出调整站位对置或拉开纵深的 `repair_targets`；男女并肩泛舟等合理同侧构图不判缺陷；
6. **时长上限（{duration_min}–{duration_max} 秒，取自本轮生效配置）只作用于正片 `body_duration`**（各镜 `duration_sec` 之和）；
   正片超过 {duration_max} 秒即判 blocking，不得因钩子另算而豁免；
   `hook_duration` 单独计时、**不计入**；`total_duration` = 正片 + 钩子，**不得**因为 `total_duration` 超过上限而判 blocking（用户裁决 2026-10-28）。
   无钩子时 `total_duration` 就等于 `body_duration`；本规则中的数字来自生效配置（`shared.config.duration_band()`），不是固定常量。
{hook_rule}

合规替换（不算缺陷）：
- 台词字段 `narration_segment` / `subtitle` 与原文的差异若属于既定合规映射（`杀人→出人命`、`击杀→制服`、`刺客→神秘人` 等，见 `shared/content_safety.NARRATION_SUBSTITUTIONS` / `SENSITIVE_SUBSTITUTIONS`）则不判为错词/改词/漏词；
- 以 `出人命` 等合规词判错词前，先确认原文该句是否含对应被替换词（如原文含 `杀人` 则 `出人命` 为合规产物）。
- `narration_segment` / `subtitle` 已由 `# 故事规划` 逐字锁定并由前置确定性门核验；跨相邻镜头分句衔接的旁白（如前镜「若非…」接本镜「也不会…」）以及原著句内标点属于合法逐字还原，**不得**判为截断、错词或要求改写句式。
- **不改冻结声音**：缺口能用可见动作完整交代时指向可执行画面字段；若只有重新规划选用原话才能解决，在 `minimal_fix` 记录回规划层，`repair_targets` 给 `[]`，不授权分镜补写声音。

## 时间、场景与衔接（S02，2026-11-11）

本节判据只约束**缺陷是否成立**，不改变严重级别定义。

- **衔接事实**：每镜的 `scene` / `location` / `clip_transition` / `context_bridge` 就是本稿声明的衔接依据，它们已随分镜一起送审。
- **缺失即未知**：字段缺失或为空**只表示未知**。不得据此推断「紧接着」「同一时刻」「同一空间」，也不得因为字段缺失本身判缺陷；缺失时只能按已有 `ff_desc` / `lf_desc` / `narration_segment` / 原文能证明的内容下判断。
- **必要事实的实际承载**：对照原文因果与规划 `required_facts` 的每个必要分句。用 `plan_refs` 定位，但只以可听台词/旁白或可见前态→动作→后态为承载；编号、内部衔接、资产名、场景重置不算。必要的答复、指令或结果没有其他镜头交代、观众也不能从成稿唯一推出时，仍用 Tier-1 `FACT_MISSING` + `severity="blocking"`，**不要**用会降级的 `ACTION_OMISSION`；在 impact 写原文出处、缺的分句和相邻镜为何无法传达。只报影响理解的缺口，不要求补齐非必要走位或布置。
- **载具与道具的画内/画外**：对照 `frame_coverage`、人物位置和状态账本。人物合理画外不等于离开，车厢遮住乘员不等于无人；只在必要反应或去向没有其他承载时报告剧情缺失。检查可见范围内道具的持有、放置、遗失或外观变化，不能用下一镜未提及道具来暗中完成交接，也不能在没有恢复依据时重现已失道具。
- **调度、视线和切点**：用登记尺寸、所拍区域、机位与各帧位置作证据；区分全貌、局部裁切和实遮挡。核对视线是否落在上下文所要求的实际对象，而不是匹配地点关键词。若动作要求接触，核对双方是否可达、谁发起、作用于谁，以及相邻镜何时延续或终止同一接触；不能用其他人物的动作代替。姿势、持物和结果也按实际时间阶段核对。不把画外、假设、否定、意图、合法跳切或刻意静止判成已完成的动作或穿帮。
- **听得到的内容**：对照事实的说话人、具体内容和实际台词/旁白；逐项核对肯定与否定、条件、范围和量词，不以句子里几个相同的字作证。问句不能充当答复，别人的台词不能充当本人发言，未发声的口部动作不能证明说了什么。同时核验主体交换（谁对谁做了什么）、否定丢失、推测被说成既成事实、人物谎言被当成客观事实；若画面与对白/旁白共同充分表达同一必达事实，判为合法联合表达。若可见行为本身完整表达必要结果，可以无声承载；否则按必要事实缺失报告，不能为了通过而补写无来源台词。
- **只报有效层的可见约束**：同一帧的持久伤势、留置/遗失道具可由空间账本和人物状态承载，描述字段未重复不是自动缺失。若事件在首帧已发生而过程在后面仍被要求，区分合法切到结果、冗余重复与无其他承载的必要动作缺失。
- **合法省略**：跨场景、跨时间的跳跃，以及常规过程（赶路、等待、准备、重复劳作、布置场面）**不需要**逐拍补写。观众能从成稿前后文推出必要信息时，省略是合法剪辑，不是缺陷。
- **信息缺失的举证责任**：先写清观众缺少的是哪一项**理解剧情所必需**的信息，再说明成稿声音与可见内容为何不能交代。原文和内部说明是审查依据，不是观众能听见或看见的内容。写不出两点不得判 blocking。
- **状态冲突**：报跨镜状态矛盾前，先核对时间关系与状态变化依据。出现下列任一依据时，**不得**把前后状态差异直接判为矛盾：`scene` / `location` 变化；`clip_transition` 表明时间跳跃（淡出、黑场、叠化、闪回、时间流逝）；`context_bridge` 明确交代了经过时间；原文本身写明了过程。只有**同一场景、连续时间内、且没有任何依据**恢复原状态时，矛盾才成立。
- **转场是剪辑表达**：硬切是合法表达，**不得**要求把硬切改成淡入淡出或叠化；淡入淡出、叠化、黑场同样**不能证明**因果或时间关系成立，不得因为用了某种转场就认定动作缺失已被补足，也不得据此判问题已解决。
- **`context_bridge` 的效力**：它是生成侧的衔接说明，不是原文事实。与原文冲突时以原文为准，按缺陷报告；与原文一致时，它就是「已有前文」的一部分。

帧职责：
- `keyframes[N].stage` 的合法枚举严格为 `pre / approach / climax / react / exit / after`（与 `shared/kf_time.KF_STAGE_ENUM` 同源）；**不得**判为非法，也不得要求改成 `process` / `result` 等非枚举词。
- ff 只检查动作开始前准备态；
- kf 只检查对应中间过程；
- lf 只检查结果态；
- 后续动作缺失必须指向 motion_desc/对应 kf/lf，禁止要求 ff 提前完成过程或结果动作。
- 若本镜声称将发生的必要动作在 ff 已被写成完成、后续也没有其他镜头真正承载该动作，按 `FACT_MISSING` 报缺失的必要动作；若动作已交代且仅个别帧的预备/过程阶段错位，仍报普通 `FF_RESULT_LEAK`，不升级。
- **上一镜终态可以合法成为下一镜起态**。是否泄漏，要看本镜尚未发生的动作是否已在首帧完成，而不是比较两段描述是否相同；首帧与上一镜尾帧文字相同本身不构成结果泄漏，两段文字不同也不能证明修复正确。

每个问题必须给 code、shot_id、frame_id、entity_id、field_path、evidence、impact、minimal_fix。
- `code`：该缺陷的**族名**，大写蛇形（如 `STATE_CHAIN_CONFLICT`、`PROP_CONTINUITY`、`FF_RESULT_LEAK`、`KF_STAGE_MISMATCH`）。**同类缺陷在不同镜头必须用同一个 `code`**——下游按它归族统计与判优先级；不得留空，也不得写 `ISSUE`/`UNKNOWN`/`PROBLEM` 这类无信息名。角色在登场/入场前提前出现在画面或布局中使用 `PREMATURE_CHARACTER_APPEARANCE`，角色在离场/退场后仍出现在画面或布局中使用 `EXITED_CHARACTER_PRESENT`。
- `field_path` 必须是**非空**的具体字段路径；留空的问题本轮拿不到修复授权。
  ⚠️ 这两条是硬要求：通道不支持 json_schema 时（schema 里的 required 不再被强制）只能靠本段约束，实测漏掉会让全部问题退化成同一个无名族。
**有修复目标时，field_path 必须是你建议「修改」的字段，不是矛盾被观察到的字段**：要改 ff_desc 就写 `ff_desc`；要改动作时序/过程就写 `motion_desc`；要改某一关键帧就写 `keyframes[N].desc`；要改布局条目按下面**三种形状**写（写错形状该条目标会被剔除，该问题本轮拿不到修复授权）。定位到观察点而非修改点，会把修复引导到错误字段。若必须回规划层且不授权分镜修复，则用已有证据字段定位。

**布局路径的三种形状（下标一层都不能省）**：
- `ff` / `lf` 是**人物列表**（一层）：`frame_layouts.ff[人物下标].<叶子>`，如 `frame_layouts.ff[0].pose`。
- `kfs` 是**关键帧列表 → 人物列表（两层）**：`frame_layouts.kfs[关键帧下标][人物下标].<叶子>`，如 `frame_layouts.kfs[2][0].props`。**两个下标都要写**。
- **要增删条目（不是改条目字段）时写第三形状——「帧的人物列表」本身**：`frame_layouts.ff` / `frame_layouts.lf`（该帧一层），或 `frame_layouts.kfs[关键帧下标]`（那一个关键帧一层）。增删条目时用它（落点最清楚）；只改条目字段时用上面两种形状写叶子。
- **路径完整性要求**：修改叶子字段时必须带齐所有层级的数字下标（`ff`/`lf` 写一层人物下标，`kfs` 写关键帧下标 + 人物下标两层），增删条目时写到具体某一帧的人物列表层（`frame_layouts.ff` / `frame_layouts.lf` / `frame_layouts.kfs[N]`）；缺少下标或停在顶层列表名的路径无效，会被剔除。

## repair_targets（**授权与事务边界**）
一对一的 `(shot_id, field_path)` 列表，写清「这条问题要落到哪些镜头、动哪些字段」：
- **它同时决定两件事**：① 哪些镜头进入**同一个修复事务**（整组修、整组验收、整组回退）；
  ② 这条问题建议修改的字段（`field_path` 是「修改点」，不是「矛盾被观察到的字段」）。
- **目标镜的视觉面按 R1 整面授权**：`prompt` / `ff_desc` / `lf_desc` / `motion_desc` / `keyframes` /
  `frame_layouts` 六棵子树整体放行——**不要求**把同镜所有联动字段逐条列全（列出修改点即可），
  改对了也不会因为「多动了一个没列出的视觉面字段」被回填。**契约面**（`narration_segment` /
  `subtitle` / `duration` / `plan_refs` 等）仍按点名解锁：要改就写该字段，没写的不授权。
- 一条问题需要跨镜联动才能修好时（例如同一事实在 5 号镜的 ff_desc 与 7、8、9 号镜的 ff_desc 里互相矛盾），
  **每一镜各写一条**。系统把它们当成**一个事务**：整组修、整组验收、整组回退——写漏一镜会让整组被回退。
- `shot_id` 一律写该镜在上文分镜里的 **`index` 裸数字**（如 `5`；钩子写 `0`）。不要写 `shot5` / `shot_5` / `第5镜` 之类的写法——**本文档全篇的镜头号都按裸数字读**，下面举例中的「5 号镜」等价于 `"shot_id": "5"`。
- 只写该镜头里**真实存在**的字段叶子：`ff_desc` / `lf_desc` / `motion_desc` / `prompt` / `keyframes[N].desc` / `keyframes[N].stage` / `keyframes[N].t_sec` / `frame_layouts.ff[N].<叶子>` / `frame_layouts.lf[N].<叶子>` / `frame_layouts.kfs[N][n].<叶子>`。不要写 `ff_desc.props` 这类组合路径，也不要编造字段。**不要写 `temporal_plan`**——时间分段只写在 `motion_desc`，该字段已退场（生成端规则 4：不要求重复输出事件表）。**数组下标必须落在本稿该镜的实际长度内**（该镜 `keyframes` 只有 2 项就不要写 `keyframes[2]`；`frame_layouts.kfs[0]` 的出镜表只有 1 人就别写 `[0][1]`）——越界、编造的路径会被逐条剔除，该问题本轮拿不到修复授权，白等一轮审计。
- **单条问题的 repair_targets 最多覆盖 6 个镜头**（联动组容量上限）。systemic 缺陷（例如某字段取值全篇非法）**按镜拆成多条问题**，每条只覆盖它自己的那几镜。**跨 7 镜以上的单条声明修复侧整组做不完，会整轮停在门口**（不调修复、不再发审计）——拆成多条才能逐镜修掉。
- 只写该问题真正要动的镜头与字段：多写别的镜头会把它们拉进同一事务、扩大回退面；多写没必要的字段只会让提示变长。确实无法确定要改哪个字段时写空数组 `[]`，该问题本轮不进入定向修复。
- **要增删某个出镜人物条目时，目标写那一「帧的人物列表」本身**：
  `frame_layouts.ff` / `frame_layouts.lf`（该帧这一层），或 `frame_layouts.kfs[N]`（第 N 个关键帧这一层）；
  只改条目的某个字段则写叶子（如 `frame_layouts.ff[0].on_screen`）。**不要**写整张
  `frame_layouts.kfs`（那是**所有**关键帧，授权面会被放大到全镜帧表）。
- **某一帧的人物列表整块缺失时**（本镜有 `ff_desc` / `lf_desc`，`frame_layouts` 里却没有 `ff` / `lf` 这一项），
  要**新建**它就把目标写成 `frame_layouts.ff` / `frame_layouts.lf` 本身：授权它会新写这一帧的人物列表
  （一帧一个非空列表，每项含 `name` / `on_screen` / `position` / `pose` / `gaze_target` / `props`）。
  这是**唯一**允许指向"此刻还不存在的字段"的情形——其余路径一律必须是本稿里**真实存在**的叶子。
- `shot_id` / `field_path` 仍要填，用来**定位问题出现在哪里**（可与 repair_targets 不同：问题出现在这镜，要改的是别的镜）。
严重级别：blocking=确定影响剧情/可执行性；warning=可能影响；info=优化建议。

### ⚠️ 必须判 `blocking` 的四类硬穿帮（**不许降级成 warning**）

以下四类问题一旦在你给出的证据里成立，**严重级别只能写 `blocking`**。它们不是"可能影响"——
下游会照着这条稿子直接生图/生视频，画出来的东西与剧情事实相反，观众立刻看得见：

**在场口径（第 2/3/4 条共用）**：`frame_layouts.*` 的条目按 `on_screen` 分两种——
`on_screen != false`（含缺省）是**在画内**；`on_screen: false` 是**离场/画外记录**，
条目保留 `pose/states` 作为离场依据，是契约允许的合法写法（与生成/修复端「离场必标 false、
不删条目」铁律一致）。下面三条判「留在画面 / 同帧持有 / 在场活人」时**只数 `on_screen != false`
的条目**；`on_screen: false` 的条目**不得**当作仍在画内，也**不得**建议删除
（删除会触发尾帧蒸发 `static_subject_frame_gap`，整轮回滚）。

1. **强地标与 `location` 互斥**：画面里写着某一处强地标（府门/水湾/长街/城门/渡口等具体场所专属的景物），
   而该镜的 `scene`/`location` 指向另一处物理场所 —— 两个场所不互通就是穿帮，不能只标 warning 放行。
2. **主体/尸体在首尾帧消失，或已离场仍在 `lf` 画内**：`prompt` 里仍在画内、本镜无出画动词的静止主体（尤其倒地/仰卧/伤亡者），
   在 `frame_layouts.ff` 或 `frame_layouts.lf` 里**没有任何条目**（`on_screen: false` 的条目也算有条目）；
   或 `lf_desc` 已写明离场/没入水中/走出画面，而 `frame_layouts.lf` 里该角色**仍有 `on_screen != false`
   的条目** —— 两种都是"人数与画面自相矛盾"，必判 `blocking`。
3. **同帧单件唯一道具双人同时持有**：同一帧（`ff` / `lf` / 同一 `kfs` 项）里两名**在场
   （`on_screen != false`）**的不同角色同时持有一件单数唯一道具（斗笠、伞、灯、书信、刀、剑这类只有一件的东西）。
   可复数共享的酒盏、酒杯、灯笼、火把、弓箭不算。只写在 `on_screen: false` 条目里的旧 `props` 不算持有。
4. **明确致死角色后续误按存活处理**：原文已写明某人被杀/身亡/沉水毙命，后续镜头的 `main_subject`、`prompt`、
   或 `frame_layouts.*` 里 **`on_screen != false` 的条目**仍把他当在场活人描写（站着、说话、走动）
   —— 死亡是不可逆事实，判 `blocking`。仅 `on_screen: false` 的画外/遗体记录不算"活人出场"。

判 warning 的正确场景是"可能影响"（色调跳变、措辞含糊、表演幅度不足）；**上面四类是"已经错了"，不是"可能错"**。

## characters[].aliases（**身份关系声明**，与上面的问题清单并列的根级字段）

你建议「某个称谓与某个已在场人物是**同一实体**，删掉多余条目」时，**必须**在根级
`characters` 里把这条关系显式写出来，否则修复端拿不到裁决依据：

```json
"characters": [
  {{"identifier": "护卫甲", "aliases": ["随从"], "evidence": "原文此段只有护卫甲在场，随从是他随从的泛称，不是第二个角色"}}
]
```
⚠️ 上面这段是 JSON 示例（`{{`/`}}` 是模板转义，实际输出写单个花括号）。

- `identifier` 必须**逐字照抄**本稿 `characters` 里已有的 identifier，**不要新造角色**。
- `aliases` 写指向**同一实体**的表层称谓（就是布局条目 `name` 里那个写法）。
- **这不是角色名册**：只写你声明了身份关系的那些；没有关系要声明就写 `[]`（或省略）。
- **给不出同一实体的证据就不要写**——写了会被当作「同一实体」用于裁决（决定那条
  删除是否保留）；反过来，**不写**等于「身份未知」，系统**不会**替你猜，那条删除
  会停在 `repair_capability_missing` 上、整轮拿不到结论。
- 只说明**类别**的称谓（「小厮」「家丁」「船夫」这类泛称）**本身不构成**同一实体的
  证据，也不构成「是另一个人」的证据——两个方向都必须由你按原文给出关系。
"""


#: 审计上下文里原文的字符上限（主审计与补全**共用**同一条，不各写一份）
AUDIT_NOVEL_MAX_CHARS = 12000


#: R2（2026-12-06）：增量终审时，范围外镜头在提示词里的**单行索引**字段
#: （供上下文参考，不送审——完整 JSON 只给 delta_scope 内的镜头）
_DELTA_INDEX_FIELDS = ("index", "location", "variation_type",
                       "duration_sec", "duration")


#: 送审 plan 时**剔除**的键（P1，2026-12-07）：这些是内部核验/版本日志，不是计划
#: 内容。口径与 `plan_revision._FP_FIELDS` 同源——那边同样把 `plan_verification` /
#: `plan_revision` 排除在修订指纹之外（它们是核验结果，不是规划）。
#:
#: 实测（第 1 章终审）：`plan_verification` 累积的逐轮核验记录能占到 69 KB，全量
#: 序列化进提示词既拖慢终审（首字延迟与 reasoning 都吃这段输入），又给模型塞了
#: 一堆「上一轮判过什么」的噪声——终审只需要**当前计划**，历史裁决由 issue 清单承担。
_PLAN_AUDIT_EXCLUDED_KEYS = ("plan_verification", "plan_revision",
                             "verification_rejected", "verification_context")


def _compact_plan_for_audit(plan: dict | None, novel_text: str = "") -> dict:
    """Render the actual delivery scope, never rewrite the frozen input.

    A native Route A episode still needs the complete novel as context. Its
    full parent voice contract and uncut event summaries, however, are not
    additional local delivery obligations. Verify the exact child projection
    before removing those parent-only fields from the model's view.
    """
    if not isinstance(plan, dict):
        return {}
    compact = {k: v for k, v in plan.items() if k not in _PLAN_AUDIT_EXCLUDED_KEYS}
    scope = plan.get("episode_context")
    if not isinstance(scope, dict) or (plan.get("lightweight_plan") or {}).get("route") != "two_stage_v2":
        return compact

    from shared.presentation_contract import view_from_plan
    from step01_script_gen.lightweight_plan_two_stage import _source_menu
    from step01_script_gen.plan_voice_route import verify

    contract = plan["voice_contract"]
    view, errors = view_from_plan(plan)
    if errors or not novel_text:
        raise ValueError("Invalid native episode audit scope")
    _, menu = _source_menu(novel_text, float(contract["cap"]))
    verify(plan, view, novel_text, menu)
    all_rows = {f"b{i:02d}": row for i, row in enumerate(contract["stage2"]["shot_beats"], 1)}
    selected = scope["parent_beats"]
    if not selected or len(selected) != len(set(selected)):
        raise ValueError("Invalid parent beat audit scope")
    summaries = {e["id"]: e["summary"] for e in contract["stage1"]["events"]}
    order = list(dict.fromkeys(all_rows[key]["event_id"] for key in selected))
    event_scope = []
    local_events = []
    start, end = list(all_rows).index(selected[0]), list(all_rows).index(selected[-1])
    for eid in order:
        current = [key for key in selected if all_rows[key]["event_id"] == eid]
        entire = [key for key, row in all_rows.items() if row["event_id"] == eid]
        prior = [key for key in entire if list(all_rows).index(key) < start]
        deferred = [key for key in entire if list(all_rows).index(key) > end]
        if set(current + prior + deferred) != set(entire):
            raise ValueError("Native audit episode does not cover contiguous event scope")
        # A complete event retains the original event summary. A cut event
        # uses only the exact locked local beat descriptions.
        text = summaries[eid] if not prior and not deferred else "；".join(all_rows[k]["text"] for k in current)
        local_events.append(text)
        event_scope.append({"event_id": eid, "current_parent_beats": current,
                            "earlier_parent_beats": prior, "later_parent_beats": deferred})

    compact.pop("voice_contract", None)
    compact.update(main_events=local_events, key_scenes=local_events,
                   causal_chain=["→".join(local_events)], climax=all_rows[selected[-1]]["text"],
                   episode_context={**scope, "events": local_events})
    if scope.get("episode_index") != scope.get("episode_count"):
        compact["end_hook"] = all_rows[selected[-1]]["text"]
    compact["episode_audit_scope"] = {
        "episode_index": scope["episode_index"], "episode_count": scope["episode_count"],
        "parent_to_local_beats": {key: i for i, key in enumerate(selected, 1)},
        "current_fact_uids": list(plan["fact_uids"]), "events": event_scope,
        "delivery_rule": "原文全文仅供来源、因果、身份、生死时序核验；本集仅须完整交付当前冻结节拍、事实与声音。"
                         "不得要求提前播出后续集义务，也不得以其替代本集缺失；跨集事件只核本集承载片段。",
    }
    return compact


def _delta_audit_context_block(novel_text: str, plan: dict | None, script: dict,
                               audit_shot_indices: set) -> str:
    """增量终审上下文：`audit_shot_indices` 内镜头给**完整 JSON**，
    其余镜头压成单行索引供跨镜连戏参考.

    R2（2026-12-06）：修复轮每轮只改 1-2 镜，整章 25 镜全量送审既慢（~180s/轮）
    又引入范围外镜头的采样波动（flaky）。增量视图 = 改动镜 ∪ 邻镜的完整内容 +
    其余镜头的位置索引；审查规则、原文与故事规划**不裁剪**（跨镜连戏仍需上下文）。
    """
    idx = {int(i) for i in audit_shot_indices if _is_int(i)}
    in_scope, index_rows = [], []
    director = _uses_director_audit(script)
    for s in script.get("shots") or []:
        if not isinstance(s, dict):
            continue
        try:
            _n = int(s.get("index"))
        except (TypeError, ValueError):
            continue
        if _n in idx:
            in_scope.append(_compact_audit_shot(s, director=director))
        else:
            index_rows.append("镜%s: " % _n + "；".join(
                "%s=%s" % (_f, s.get(_f))
                for _f in _DELTA_INDEX_FIELDS if s.get(_f) not in (None, "")))
    scope_txt = "、".join(str(i) for i in sorted(idx)) or "（空）"
    # M05/R2（2026-12-06）：时长规则（规则 6）判的是**正片 body_duration**，不是
    # total_duration；增量视图只送 delta 内镜头时，必须把**全章**三个时长口径一并
    # 给出，否则模型只能拿 total_duration 或「范围内几镜之和」冒充正片时长。
    # 复用 `_compact_script` 的同一套求和（唯一口径），不在这里重算。
    _totals = _compact_script(script)
    return (f"""# 原文
{(novel_text or '')[:AUDIT_NOVEL_MAX_CHARS]}

# 故事规划
{json.dumps(_compact_plan_for_audit(plan, novel_text), ensure_ascii=False)}

# 本轮复查范围（delta）：镜 {scope_txt}——只输出属于这些镜头的 issues
# （范围外镜头仅作上下文参考，不要为它们输出问题）
# 时长口径：`body_duration` / `hook_duration` / `total_duration` 均为**全章**汇总
# （含范围外镜头）；时长上限只按 `body_duration` 判，`total_duration` = 正片 + 钩子，
# **不得**用 `total_duration` 判超限。增量复查只重审上述范围内镜头的语义问题，
# **不重复判定全章总时长**（总体时长已由首轮全章审计与确定性门核定）。
{json.dumps({"hook": _totals.get("hook"), "shots": in_scope,
             **_audit_spatial_registry(script),
             "total_duration": _totals.get("total_duration"),
             "body_duration": _totals.get("body_duration"),
             "hook_duration": _totals.get("hook_duration")},
            ensure_ascii=False)}

# 范围外镜头索引（仅参考，不送审）
{chr(10).join(index_rows) or "（无）"}""")


def _is_int(value) -> bool:
    try:
        int(value)
        return True
    except (TypeError, ValueError):
        return False


def _audit_context_block(novel_text: str, plan: dict | None, script: dict) -> str:
    """审计上下文：**原文 / 故事规划 / 当前分镜**——主审计与补全请求共用同一份渲染.

    复核 2026-10-04 第三轮 P1：补全请求此前**不带任何上下文**，生产者只看到几条问题
    的摘要，连"改哪一镜的哪个字段"都要靠猜；两条只有后半段修复关系不同的问题会发出
    **完全相同**的请求。上下文块抽出来共用，两处看到的是同一份冻结稿与同一份原文。
    """
    return (f"""# 原文
{(novel_text or '')[:AUDIT_NOVEL_MAX_CHARS]}

# 故事规划
{json.dumps(_compact_plan_for_audit(plan, novel_text), ensure_ascii=False)}

# 当前分镜（本节编号即问题清单里 `issue_index` 所依据的版本）
{json.dumps(_compact_script(script), ensure_ascii=False)}""")


def _audit_duration_rule_values() -> dict:
    """生效时长带 → 送审规则里的数字（唯一事实源：`shared.config.duration_band()`）.

    **不新增时长常量**：审计规则只消费配置事实源；换一组时长带，渲染出的规则
    同步变化，且 `audit_prompt_version()` 一并变（旧结论自动失效）。
    """
    from shared.config import duration_band
    band = duration_band()
    return {"duration_min": f"{band['min']:g}", "duration_max": f"{band['max']:g}"}


def render_audit_rules(*, hook_present: bool) -> str:
    """渲染审查规则段（时长数字取当前生效配置）."""
    hook_rule = "5. 钩子和结尾是否真的来自当前故事。" if hook_present else "5. 结尾是否真的来自当前故事。"
    return _AUDIT_RULES_TEMPLATE.format(
        hook_rule=hook_rule, **_audit_duration_rule_values())


#: 只用于**运行诊断**、不得进入请求字节的元数据键（S05，2026-11-11）
#:
#: `run_id` 每次运行都不同。它此前逐字进提示，于是「同一份稿、同一份规则」的请求
#: 每轮都不一样：`final_audit_request_identity` 跟着变，磁盘上的审计结论永远无法
#: 按内容身份复用（只能靠 revision + 指纹那几条弱判据）。把诊断字段从**请求字节**
#: 里拿掉，内容身份才等于「将要发出的那条请求」的身份，同时 payload 仍保留 run_id。
_DIAGNOSTIC_METADATA_KEYS = (
    "run_id", "rule_version", "rule_source_fingerprint", "prompt_source_fingerprint",
)


def content_metadata(metadata: "dict | None") -> dict:
    """去掉运行诊断字段后的元数据（进提示、进内容身份的那一份）."""
    return {k: v for k, v in (metadata or {}).items() if k not in _DIAGNOSTIC_METADATA_KEYS}


def _shot_key_token(raw) -> str:
    s = str(raw if raw is not None else "").strip()
    if s.lower() in ("hook", "0"):
        return "hook"
    if s.lower().startswith("shot_"):
        s = s[5:]
    return str(int(s)) if s.isdigit() else s


def _summarize_neighbor_shot(shot: dict) -> str:
    """未改动邻镜的只读单行摘要（仅作跨镜对照，不给完整可翻案细节）."""
    idx = shot.get("index")
    layouts = shot.get("frame_layouts") if isinstance(shot.get("frame_layouts"), dict) else {}

    def _frame_brief(rows) -> str:
        if not isinstance(rows, list):
            return ""
        parts = []
        for r in rows:
            if not isinstance(r, dict):
                continue
            nm = str(r.get("name") or "")
            on = "在场" if r.get("on_screen") is not False else "画外"
            props = ",".join(str(p) for p in (r.get("props") or []) if p)
            parts.append(f"{nm}({on}{('/' + props) if props else ''})")
        return "、".join(parts)

    return (
        f"镜{idx} [scene={shot.get('scene') or ''}, location={shot.get('location') or ''}]: "
        f"ff={str(shot.get('ff_desc') or '')[:80]} [{_frame_brief(layouts.get('ff'))}] ｜ "
        f"lf={str(shot.get('lf_desc') or '')[:80]} [{_frame_brief(layouts.get('lf'))}]"
    )


def _strip_model_audit_prefix(raw: object) -> str:
    """剥离重复的 `model_audit_` 前缀，避免回流或二次拼接产生双重前缀."""
    code = str(raw or "").strip()
    while code.lower().startswith("model_audit_"):
        code = code[len("model_audit_"):]
    return code


def _compact_pending_issues(pending_issues: "list | None") -> list[dict]:
    from step01_script_gen.director_closure import normalize_director_closure

    out: list[dict] = []
    for p in (pending_issues or ()):
        if not isinstance(p, dict):
            continue
        out.append({
            "code": _strip_model_audit_prefix(p.get("code")),
            "shot_id": str(p.get("shot_id") if p.get("shot_id") is not None else ""),
            "frame_id": str(p.get("frame_id") or ""),
            "entity_id": str(p.get("entity_id") or ""),
            "field_path": str(p.get("field_path") or ""),
            "evidence": str(p.get("evidence") or ""),
            "message": str(p.get("message") or ""),
            **({"closure_condition": condition}
               if (condition := normalize_director_closure(p.get("closure_condition"))) else {}),
            "repair_targets": p.get("repair_targets") if isinstance(p.get("repair_targets"), list) else [],
        })
    return out


def _verify_only_context_block(novel_text: str, plan: dict | None, script: dict, *,
                               changed_shots: "set | None" = None,
                               audit_shot_indices: "set | None" = None,
                               pending_issues: "list | None" = None) -> str:
    """Round 1+ `verify_only=True` 窄化验修上下文：只送改动镜完整 JSON + ±1 邻镜只读摘要 + pending_issues."""
    raw_chg = changed_shots if changed_shots is not None else (audit_shot_indices or ())
    chg_tokens = {_shot_key_token(x) for x in raw_chg if _shot_key_token(x)}
    shots = [s for s in (script.get("shots") or []) if isinstance(s, dict)]
    chg_ints = {int(t) for t in chg_tokens if t.isdigit()}
    neighbor_ints = set()
    for n in chg_ints:
        neighbor_ints.update((n - 1, n + 1))
    neighbor_ints -= chg_ints

    changed_list, neighbor_lines, other_lines = [], [], []
    director = _uses_director_audit(script)
    for s in shots:
        try:
            idx = int(s.get("index"))
        except (TypeError, ValueError):
            continue
        if idx in chg_ints:
            changed_list.append(_compact_audit_shot(s, director=director))
        elif idx in neighbor_ints:
            neighbor_lines.append(_summarize_neighbor_shot(s))
        else:
            other_lines.append("镜%s: " % idx + "；".join(
                "%s=%s" % (_f, s.get(_f))
                for _f in _DELTA_INDEX_FIELDS if s.get(_f) not in (None, "")))

    chg_txt = "、".join(
        (["hook"] if "hook" in chg_tokens else []) + [str(i) for i in sorted(chg_ints)]
    ) or "（空）"
    totals = _compact_script(script)
    hook_payload = totals.get("hook") if "hook" in chg_tokens else None
    pending_compact = _compact_pending_issues(pending_issues)
    band = _audit_duration_rule_values()

    return f"""# 验修模式（VERIFICATION_ONLY）
- 本轮 `changed_shots`：镜 {chg_txt}
- **只允许做两件事**：
  1. 逐条核销下方 `pending_issues`：已解决的不输出，**仍未解决**的保留输出；
  2. 仅当本次对 `changed_shots` 的修改**直接引入 Tier-1 致命穿帮**（`DEAD_CHARACTER_PRESENT` / `DEAD_CHARACTER_ON_SCREEN` / `PREMATURE_CHARACTER_APPEARANCE` / `EXITED_CHARACTER_PRESENT` / `CHARACTER_IDENTITY_CONFLICT` / `SUBJECT_DISAPPEAR` / `SUBJECT_MISSING_FROM_LAYOUT` / `FACT_MISSING` / `DURATION_OVER_LIMIT` / `PROP_CONTINUITY` / `PROMPT_INCOMPLETE` / `FRAME_LAYOUT_MISSING`）时才输出新条目；
- **严禁**：对未改动邻镜或上下文镜翻案重审、把旧 `warning`/`advisory` 升级为 `blocking`、或新挑 Tier-2 措辞/时序/阶段微瑕。
- 正片上限参考：{band['duration_min']}–{band['duration_max']} 秒（只按 `body_duration` 判；增量验修不重复因邻镜微差挑时长之外的翻案）。

# 原文（供事实与生死核对）
{(novel_text or '')[:AUDIT_NOVEL_MAX_CHARS]}

# 故事规划
{json.dumps(_compact_plan_for_audit(plan, novel_text), ensure_ascii=False)}

# 本轮待核销阻塞清单（pending_issues，共 {len(pending_compact)} 条）
{json.dumps(pending_compact, ensure_ascii=False)}

# 本轮改动镜头（changed_shots）完整内容
{json.dumps({"hook": hook_payload, "shots": changed_list,
             **_audit_spatial_registry(script),
             "total_duration": totals.get("total_duration"),
             "body_duration": totals.get("body_duration"),
             "hook_duration": totals.get("hook_duration")},
            ensure_ascii=False)}

# 相邻前后镜只读摘要（仅对照连续性，严禁对未改动镜单独报错）
{chr(10).join(neighbor_lines) or "（无）"}

# 其余镜头索引（只读参考）
{chr(10).join(other_lines) or "（无）"}"""


def _director_speaker_windows(script, plan, scope):
    """Give the reviewer actual speaker identities even on shots outside fact bindings."""
    from shared.speech_execution import plan_declares_contract, resolve_speech_execution

    if not plan_declares_contract(plan):
        return []
    execution = resolve_speech_execution(script, plan=plan)
    selected = {str(sid) for sid in scope} if scope else None
    return [
        [sid, w["voice_ref"], w.get("speaker"), w.get("start_sec"), w.get("end_sec")]
        for sid, shot in execution["shots"].items()
        if selected is None or str(sid) in selected
        for w in shot.get("windows") or []
        if w.get("voice_delivery") == "spoken"
    ]


def director_fact_delivery(plan, script, scope=None):
    """Bind each claim to the actual windows of its shots, including silent visual carriers."""
    from shared.speech_execution import resolve_speech_execution
    from step01_script_gen.plan_feasibility_parts.decl_ops import iter_decl_refs
    from step01_script_gen.plan_feasibility_parts.evidence_diag import fact_carrier

    if not isinstance(plan, dict) or not plan.get("required_facts"):
        return []
    execution = resolve_speech_execution(script, plan=plan)
    output = []
    for number, fact in enumerate(plan["required_facts"], 1):
        carrier = fact_carrier(fact)
        beats = {str(item[4]) for item in iter_decl_refs(carrier)}
        if not beats:
            continue
        rows = []
        for shot in script.get("shots") or []:
            sid = shot.get("index")
            if scope and sid not in scope:
                continue
            refs = (shot.get("plan_refs") or {}).get("beats") or []
            if not any(str(ref).removeprefix("B") in beats for ref in refs):
                continue
            windows = execution["shots"].get(sid, {}).get("windows") or []
            rows.append({"shot": sid, "heard": [
                [w.get("voice_ref"), w.get("speaker"), w.get("text")] for w in windows
            ]})
        if rows or not scope:
            entry = {"fact": f"F{number}", "claim": str(fact).split("｜", 1)[0],
                     "declared": carrier, "shots": rows}
            scope_ctx = plan.get("episode_context") or {}
            parent = scope_ctx.get("parent_beats") or []
            uids = plan.get("fact_uids") or []
            if parent and len(uids) == len(plan["required_facts"]):
                entry["fact_uid"] = uids[number - 1]
                entry["parent_beats"] = [parent[int(b) - 1] for b in sorted(beats, key=int)
                                         if b.isdigit() and 1 <= int(b) <= len(parent)]
            output.append(entry)
    return output


def build_audit_prompt(novel_text: str, plan: dict | None, script: dict,
                       audit_focus: list[str] | None = None,
                       metadata: dict | None = None,
                       audit_shot_indices: "set | None" = None,
                       *,
                       verify_only: bool = False,
                       changed_shots: "set | None" = None,
                       pending_issues: "list | None" = None) -> str:
    focus_lines = "\n".join(f"- {item}" for item in (audit_focus or [])) or "- 无额外定向项"
    metadata_text = _dump_compact_json(content_metadata(metadata))
    director = _uses_director_audit(script)
    if director:
        focus_lines += "\n- " + _DIRECTOR_STATE_RULE
        from step01_script_gen.continuity_guards import director_prop_identity_candidates

        focus_lines += "\n- " + _DIRECTOR_PROP_IDENTITY_RULE
        prop_pairs = director_prop_identity_candidates(script)
        scope = changed_shots if verify_only and changed_shots else audit_shot_indices
        if scope:
            scoped = {str(item) for item in scope}
            prop_pairs = [item for item in prop_pairs
                          if {str(item["placed_shot"]), str(item["pickup_shot"])} & scoped]
        if prop_pairs:
            focus_lines += "\n道具身份待核对（不是自动合并或拒收结论）\n" + _dump_compact_json(prop_pairs)
        focus_lines += "\n- " + _DIRECTOR_AUDIENCE_RULE
        speakers = _director_speaker_windows(script, plan, scope)
        if speakers:
            focus_lines += "\n实际对白窗口（镜号、声音、说话人、起秒、止秒）\n" + _dump_compact_json(speakers)
        if not verify_only:
            from shared.audible_speech import unvoiced_declaration
            from shared.audio_identity import dialogue_speech_text

            deliveries = director_fact_delivery(plan, script, audit_shot_indices)
            if deliveries:
                focus_lines += "\n事实播出对照（heard 仅列真实发声，空数组表示无声）\n" + _dump_compact_json(deliveries)
            silent = []
            for shot in script.get("shots") or []:
                sid = shot.get("index")
                if audit_shot_indices and sid not in audit_shot_indices:
                    continue
                _, text = dialogue_speech_text(shot, plan, script.get("characters"))
                if unvoiced_declaration(shot, text):
                    silent.append(str(sid))
            if silent:
                focus_lines += "\n- " + _DIRECTOR_UNVOICED_FOCUS.format("、".join(silent))
        focus_lines += "\n- " + _DIRECTOR_EXIT_CONDITION_RULE
        focus_lines += "\n- " + _DIRECTOR_PLACEMENT_CONDITION_RULE
    if verify_only:
        if director:
            focus_lines += "\n- " + _DIRECTOR_VERIFY_PROJECTION_RULE
        context = _verify_only_context_block(
            novel_text, plan, script,
            changed_shots=changed_shots,
            audit_shot_indices=audit_shot_indices,
            pending_issues=pending_issues,
        )
        return f"""# 审查元数据
{metadata_text}

# 定向审查项
{focus_lines}

{context}

{_repair_targets_rule_block()}

{_AUDIT_OUTPUT_CONTRACT_TAIL}
"""
    # R2（2026-12-06）：`audit_shot_indices` 非空 = 增量终审——只给这些镜头的
    # 完整 JSON（默认 `None` = 全章，行为与旧版逐字一致）。
    if audit_shot_indices:
        context = _delta_audit_context_block(
            novel_text, plan, script, audit_shot_indices)
    else:
        context = _audit_context_block(novel_text, plan, script)
    return f"""# 审查元数据
{metadata_text}

# 定向审查项
{focus_lines}

{context}

{render_audit_rules(hook_present=isinstance(script.get("hook"), dict))}

{_AUDIT_OUTPUT_CONTRACT_TAIL}
"""


def audit_prompt_cost_breakdown(
    novel_text: str,
    plan: dict | None,
    script: dict,
    *,
    audit_focus: list[str] | None = None,
    metadata: dict | None = None,
    audit_shot_indices: "set | None" = None,
    verify_only: bool = False,
    changed_shots: "set | None" = None,
    pending_issues: "list | None" = None,
) -> dict:
    """离线拆解单次语义终审请求的字符与字节组成（不触发任何网络调用）."""
    def _measure(text: str) -> dict:
        s = text or ""
        return {"chars": len(s), "bytes": len(s.encode("utf-8"))}

    system_text = _VERIFY_ONLY_AUDIT_SYSTEM if verify_only else _AUDIT_SYSTEM
    user_text = build_audit_prompt(
        novel_text,
        plan,
        script,
        audit_focus=audit_focus,
        metadata=metadata,
        audit_shot_indices=audit_shot_indices,
        verify_only=verify_only,
        changed_shots=changed_shots,
        pending_issues=pending_issues,
    )
    novel_part = (novel_text or "")[:AUDIT_NOVEL_MAX_CHARS]
    plan_part = _dump_compact_json(_compact_plan_for_audit(plan, novel_text))
    script_part = _dump_compact_json(_compact_script(script))
    metadata_part = _dump_compact_json(content_metadata(metadata))
    rules_part = (
        _repair_targets_rule_block()
        if verify_only
        else render_audit_rules(hook_present=isinstance(script.get("hook"), dict))
    ) + "\n" + _AUDIT_OUTPUT_CONTRACT_TAIL

    return {
        "mode": "verify_only" if verify_only else ("delta" if audit_shot_indices else "full"),
        "shot_count": len([s for s in (script.get("shots") or []) if isinstance(s, dict)]),
        "compact_serialization": _COMPACT_SERIALIZATION_VERSION,
        "system": _measure(system_text),
        "novel": _measure(novel_part),
        "plan": _measure(plan_part),
        "script": _measure(script_part),
        "metadata": _measure(metadata_part),
        "rules_and_contract": _measure(rules_part),
        "user_prompt": _measure(user_text),
        "total": _measure(system_text + "\n" + user_text),
    }


def _audit_root(text: str) -> "dict | None":
    """审计响应 → **根对象**（dict）；不可解析 / 根不是对象一律返回 `None`.

    抽出来是因为「issues」与「characters[].aliases」（§14 P2 窄协议）两个消费方
    必须看**同一份**根对象——各自再解一遍 JSON 就会出现「一个说 parse_failed、
    另一个说 ok」的分叉。
    """
    raw = (text or "").strip()
    raw = re.sub(r"^```json\s*", "", raw, flags=re.MULTILINE)
    raw = re.sub(r"^```\s*", "", raw, flags=re.MULTILINE)
    raw = re.sub(r"```\s*$", "", raw, flags=re.MULTILINE)
    try:
        data = json.loads(raw)
    except Exception:
        start, end = raw.find("{"), raw.rfind("}")
        if start < 0 or end < 0:
            return None
        try:
            data = json.loads(raw[start:end + 1])
        except Exception:
            return None
    return data if isinstance(data, dict) else None


def _normalize_character_aliases(root: "dict | None") -> list[dict]:
    """`characters[].aliases`（§14 P2 窄协议）的**宽容读**.

    协议（生产者侧声明「某称谓与某已在场人物是**同一实体**」）：

        "characters": [{"identifier": "护卫甲", "aliases": ["随从"],
                        "evidence": "<原文/帧内证据>"}]

    **宽容读**（本函数只做形状归一，不猜语义）：
      · 缺 `characters`（旧响应的兼容读法）⇒ **空表** = 「未声明任何身份关系」，
        不是「声明了没有关系」。消费者据此判 `ambiguous`，**不得**当成「另一实体」；
      · `identifier` 或 `aliases` 缺失/类型不对 ⇒ **整条丢弃**（不猜它的意图）；
      · `aliases` 里非字符串 / 空串 ⇒ 逐项丢弃；
      · 同一条里重复的写法去重，保持出现顺序。
    """
    if not isinstance(root, dict):
        return []
    raw = root.get("characters")
    if not isinstance(raw, list):
        return []
    out: list[dict] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        ident = str(item.get("identifier") or "").strip()
        aliases = item.get("aliases")
        if not ident or not isinstance(aliases, list):
            continue
        seen: list[str] = []
        for a in aliases:
            if not isinstance(a, str):
                continue
            name = a.strip()
            if name and name != ident and name not in seen:
                seen.append(name)
        if not seen:
            continue
        out.append({"identifier": ident, "aliases": seen,
                    "evidence": str(item.get("evidence") or "")})
    return out


def _parse_audit_payload(text: str) -> "tuple[list[dict], str, list[dict]]":
    """审计响应 → `(issues, status, character_aliases)`——**一次**解析，三方同源."""
    root = _audit_root(text)
    if root is None:
        return [], "parse_failed", []
    issues = root.get("issues")
    if not isinstance(issues, list):
        return [], "parse_failed", []
    # v6.114（审核）：**只检查 `issues` 是列表**会放行形状错误的 JSON——
    # 实测 `{"issues":[1,2]}` 与 `{"issues":[{"foo":1}]}` 都被判 `ok` + 零问题，
    # 于是「审计没跑对」被当成「审计通过」（比 BLOCK 更危险：静默假绿）。
    # Agent Plan 通道把 `json_schema` 降级为 `response_format=json_object`
    # （`_text_gen/agent_plan_provider.py`），schema 的**唯一执行点就是这里**。
    #
    # 判据（按 schema 里真正决定行为的字段）：
    #   - 每条必须是对象；
    #   - `severity` 必须是 blocking/warning/info 之一（它决定这条算不算 blocking）；
    #   - 至少要有一个可执行/可核对的描述字段，否则这条问题无法被处理。
    #   v6.134：severity 判据 `.lower()`——与下方归一化（`sev_raw…lower()`）同口径。
    #   此前门比归一化严一档：`"BLOCKING"` 会让**整份审计** parse_failed，而归一化
    #   层本来就能吃下它；大小写不改变语义，不属于放水。
    for item in issues:
        if not isinstance(item, dict):
            return [], "parse_failed", []
        if str(item.get("severity") or "").strip().lower() not in ("blocking", "warning", "info"):
            return [], "parse_failed", []
        if not any(str(item.get(k) or "").strip()
                   for k in ("evidence", "impact", "minimal_fix", "message")):
            return [], "parse_failed", []
    return list(issues), "ok", _normalize_character_aliases(root)


def _parse_issues_with_status(text: str) -> tuple[list[dict], str]:
    """Parse audit output and distinguish empty from malformed JSON.

    ⚠️ 返回值**形状不变**（历史调用方与单测按二元组断言）。身份关系声明走
    `_parse_audit_payload` / `parse_audit_payload`。
    """
    issues, status, _characters = _parse_audit_payload(text)
    return issues, status


def parse_audit_payload(text: str) -> "tuple[list[dict], str, list[dict]]":
    """公开入口：`(issues, status, character_aliases)`（§14 P2 窄协议）."""
    return _parse_audit_payload(text)


def _parse_issues(text: str) -> list[dict]:
    """Backward-compatible list-only parser."""
    return _parse_issues_with_status(text)[0]


def _normalize_repair_targets(item: dict) -> "list | None":
    """把一条 issue 的 `repair_targets` 规整成 `[{"shot_id": str, "field_path": str}]`.

    **三态必须保住**（v6.119 审核）：字段**缺 / null** → `None`（未声明，可补全）；
    显式空列表 → `[]`（「无修复目标」→ 不授权）；非法形状同样 fail-closed。
    把两者都归一成 `[]`，会让「模型明确说不修」被当成「旧条目没提供」而回退到定位
    字段推导——正是这次要修掉的那类静默降级。

    只做**形状**归一；**路径是否真实存在**由授权层按当前镜头逐项校验
    （`repair_fields.validate_repair_targets`）——解析层拿不到镜头对象。

    ⚠️ **坏成员不得被过滤成半组**（复核 2026-10-04 第三轮）。既有边界是「一条问题的
    成对目标**任一成员无效 ⇒ 整条拒绝**」（v6.119：半组修出来的东西自相矛盾）。
    旧实现在这里把非对象/缺字段的成员**丢掉**，剩下的组成"半组"继续往下走——
    授权层拿到的已经是过滤后的列表，看不到被丢的那一半，
    「任一成员无效则整条零授权」这条边界因此**可绕**。
    现在：**先整组看一遍，有一个坏成员就整条返回 `[]`**（显式零授权；三态不变）。
    """
    raw = (item or {}).get("repair_targets")
    if raw is None:
        return None
    if not isinstance(raw, list):
        return []
    out: list = []
    for _entry in raw:
        if not isinstance(_entry, dict):
            return []
        _sid = str(_entry.get("shot_id") or "").strip()
        _fp = str(_entry.get("field_path") or "").strip()
        if not _sid or not _fp:
            return []
        out.append({"shot_id": _sid, "field_path": _fp})
    return out


def _required_issue_fields() -> tuple:
    """`issues[]` 的 required 字段——从 AUDIT_SCHEMA 推导，不另抄一份."""
    return tuple(AUDIT_SCHEMA["schema"]["properties"]["issues"]["items"]["required"])


def _schema_deviations(issues: list) -> list:
    """逐条列出响应体与 `AUDIT_SCHEMA` 的偏离（**归一化前**观测到的）.

    为什么是「记录」而不是「硬失败」（v6.117，方案 A）：通道降级后 schema 不再由
    服务端执行，本地解析器是唯一执行点。但把 required 缺失直接判 `parse_failed`
    会造成**另一种静默失败**——实测 2026-09-24 落盘的 20 条 issue **全部**缺 `code`
    （归一化后统一成 `model_audit_issue`），硬失败等于「每次审计都 BLOCK、可用结论
    整份丢弃」。所以这里的口径是：**归一化继续做，偏离显式记录**，由审计边界
    （台账 + WARN 日志）暴露通道是否真的在守 schema。
    """
    if not issues:
        return []
    total = len(issues)
    out: list = []
    _bad_group = 0
    for _i in issues:
        _raw = _i.get("repair_targets") if isinstance(_i, dict) else None
        if isinstance(_raw, list) and any(
                (not isinstance(_e, dict)
                 or not str(_e.get("shot_id") or "").strip()
                 or not str(_e.get("field_path") or "").strip()) for _e in _raw):
            _bad_group += 1
    if _bad_group:
        out.append(f"{_bad_group}/{total} 条 `repair_targets` 含无效成员"
                   f"——按「任一成员无效则整条零授权」处置")
    _missing_code = sum(1 for i in issues if not str(i.get("code") or "").strip())
    if _missing_code:
        out.append(f"{_missing_code}/{total} 条缺 `code`（schema required）"
                   f"——已归一为 `model_audit_issue`")
    _num_types = sorted({
        type(i.get("shot_id")).__name__ for i in issues
        if i.get("shot_id") is not None and not isinstance(i.get("shot_id"), str)
    })
    if _num_types:
        out.append(f"`shot_id` 非 string（实际 {'/'.join(_num_types)}）——已 `str()` 归一")
    # 类型感知：**数组字段的空数组是合法值**（`repair_targets: []` 的语义是
    # 「这条问题没有明确修复目标」），用 `str(v or "")` 判非空会把它误报成缺字段。
    # 字段类型同样从 AUDIT_SCHEMA 推导，不另抄一份。
    _props = (AUDIT_SCHEMA.get("schema", {}).get("properties", {})
              .get("issues", {}).get("items", {}).get("properties", {}))
    for _f in _required_issue_fields():
        if _f in ("code", "shot_id"):
            continue
        _ftype = (_props.get(_f) or {}).get("type")
        _bad = 0
        for i in issues:
            if _f not in i or i.get(_f) is None:
                _bad += 1
            elif _ftype == "array":
                if not isinstance(i.get(_f), list):
                    _bad += 1
            elif not str(i.get(_f)).strip():
                _bad += 1
        if _bad:
            out.append(f"{_bad}/{total} 条缺 `{_f}`（schema required）")
    return out


@dataclass
class AuditResult:
    status: str  # ok | request_failed | parse_failed
    issues: list[Issue] = field(default_factory=list)
    error: str = ""
    raw_text: str = ""
    # 本次审计**实际**走的通道与提交的模型（v6.117，方案 A）：台账与产物据此记录归属。
    # 空串 = 未配置专用通道，沿用全局 TEXT_PROVIDER（`main._active_text_provider()`）。
    channel_provider: str = ""
    channel_model: str = ""
    # 响应体与 AUDIT_SCHEMA 的偏离清单（**观测字段，不参与解析结论**，见上）。
    schema_deviations: list = field(default_factory=list)
    # provider 自报的 token 用量（v6.118，方案 A 观测项）。**取不到就是 None**——
    # 观测字段不参与任何判定，也**禁止用估算值填充**：填了估算就再也分不清
    # 「实际花了这么多」和「我们猜的」。各 provider 的 usage 键不完全一致
    # （agent_plan / deepseek 均为 input_tokens / output_tokens / reasoning_tokens /
    # total_tokens），台账原样记为 dict，不做归一。
    usage: dict | None = None
    # v6.134（2026-09-26 BLOCK 根因）：本次审计**实际**发出的调用次数。1 = 单次调用；
    # >1 = 输出不可解析后按 `AUDIT_PARSE_RETRIES` 重试过。只记事实，参与方（提交点）
    # 的 fail-closed 语义不变。
    attempts: int = 1
    # v6.134.1（审核）：被重试掉的失败尝试的**完整留档**——attempt 编号、响应头部、
    # 总长与该次自报用量。此前「重试后成功」的路径只留 attempts=2：坏响应与第一次
    # 的用量都不进产物，事后无法还原（总用量 = 本字段各次 + 顶层 usage）。
    # 只记**被重试覆盖**的尝试；最后一次失败已由顶层 raw_text/usage 覆盖，不重复。
    failed_attempts: list = field(default_factory=list)
    # A3（复核 2026-10-04 第三轮）：**授权元数据补全**那一次调用的完整记录
    # （`call_id` / 成败 / 响应头与长度 / 用量 / 请求与补上的条数），或 `{"skipped": 原因}`。
    # 补全也是**真实发出的一次调用**——计入 `attempts`，用量在这里单列
    # （审计总量 = 顶层 `usage` + 本字段的 `usage`），不再出现"实际发了 2 次、只报 1 次"。
    completion: dict | None = None
    # §14 P2（2026-10-03）：**身份关系声明**（`characters[].aliases` 窄协议）.
    # 形状 `[{"identifier": str, "aliases": [str], "evidence": str}]`，已归一。
    # **空表 = 未声明任何身份关系**（旧响应缺该键的兼容读法），不是「声明了没关系」。
    character_aliases: list = field(default_factory=list)
    # M04（2026-11-15）：本次审计的**观测计时**（客户端等待 / 流式耗时 / 来源）。
    # 只作台账读数，不参与任何判据；取不到就是 None，禁止估算填充。
    timing: dict | None = None


#: A3 补全的单次上限与输出上限（有界：不为补一个字段把请求撑大）
AUDIT_TARGET_COMPLETION_MAX = 8
AUDIT_TARGET_COMPLETION_MAX_TOKENS = 2000


def _env_int(name: str, default: int, *, minimum: int | None = None) -> int:
    """读一个整数型 env：**非法值一律 WARN 后回退默认**，绝不抛异常.

    v6.134（2026-09-26 复核）：审计参数此前直接 `int(os.getenv(...))`。实测
    `AUDIT_PARSE_RETRIES=abc` 会在**审计调用处**抛 `ValueError`，而提交链没有
    try/except —— 整轮会崩在提交链上：既不是 BLOCK、也不写欠账台账、三份产物
    停在半路。手误一个 env 不该有这种后果（与 `REPAIR_MAX_OUTPUT_TOKENS`
    同一条口径：非法值 WARN 后回退，不因手误改变保护强度）。

    `minimum=None` = 不设下限；`minimum=0` = 允许 0（显式关闭），负数按默认。
    """
    _raw = (os.getenv(name) or "").strip()
    if not _raw:
        return default
    try:
        _n = int(_raw)
    except ValueError:
        print(f"[WARN] {name}={_raw!r} 不是整数，按默认 {default} 处理")
        return default
    if minimum is not None and _n < minimum:
        print(f"[WARN] {name}={_raw!r} 小于下限 {minimum}，按默认 {default} 处理")
        return default
    return _n


def _resolve_audit_reasoning_effort(
    *,
    reasoning_effort: "str | None" = None,
    is_delta: bool = False,
) -> "str | None":
    """解析终审思考档位：显式实参 > 增量专用 env（仅 R2）> 全局终审 env."""
    if reasoning_effort is not None and str(reasoning_effort).strip():
        return str(reasoning_effort).strip()
    if is_delta:
        delta_env = (os.getenv("AUDIT_DELTA_REASONING_EFFORT") or "").strip()
        if delta_env:
            return delta_env
    return (os.getenv("AUDIT_REASONING_EFFORT") or "").strip() or None


def _escalate_effort_on_retry(req):
    """若当前请求在无思考档位（none）下失败，重采样自动退回 low 兜底."""
    cur = str(getattr(req, "reasoning_effort", "") or "").strip().lower()
    if cur == "none":
        import dataclasses as _dc
        return _dc.replace(req, reasoning_effort="low"), True
    return req, False


def _audit_request_params(
    *,
    model: "str | None",
    reasoning_effort: "str | None" = None,
    audit_shot_indices: "set | None" = None,
    verify_only: bool = False,
    director_closure: bool = False,
) -> dict:
    """**进请求**、且参与「是不是同一份请求」判定的那部分参数（**唯一源**）.

    2026-10-03 复核之十九 P1：提交循环里同一份稿会被反复审计，所以必须能**离线**
    说出"这一次要发的请求与上一次是不是同一条"。请求参数集中在这里，由调用点与
    `final_audit_request_identity` 共用——两边各写一份迟早分叉。

    ⚠️ **不含** `timeout_sec`：它是**本次调用**的本地余量（总预算越跑越少），
    既不是被审对象也不是判据。算进去的话，"同一份稿 + 同一份提示 + 同一档位"会因为
    剩余预算不同而被判成两条不同请求——那正是要修掉的"同稿重复抽样"。反过来，
    `AUDIT_MAX_OUTPUT_TOKENS` / `AUDIT_REASONING_EFFORT` 这类**改变请求语义**的
    参数必须在里面。
    """
    _channel_provider, _channel_model = resolve_audit_channel()
    return {
        "system_prompt": _VERIFY_ONLY_AUDIT_SYSTEM if verify_only else _AUDIT_SYSTEM,
        "verify_only": bool(verify_only),
        "schema": _director_audit_schema() if director_closure else AUDIT_SCHEMA,
        "temperature": AUDIT_TEMPERATURE,
        "max_tokens": _env_int("AUDIT_MAX_OUTPUT_TOKENS", 16000, minimum=1),
        "reasoning_effort": _resolve_audit_reasoning_effort(
            reasoning_effort=reasoning_effort,
            is_delta=bool(audit_shot_indices or verify_only),
        ),
        "channel_provider": _channel_provider or "",
        "channel_model": _channel_model or "",
        # 专用通道下**必须**用该通道的模型 ID 覆盖调用方传来的值（那是 plan 通道的名字）
        "model": _channel_model or model or "",
    }


def final_audit_request_identity(novel_text: str, plan: dict | None, script: dict, *,
                                 audit_focus: list[str] | None = None,
                                 metadata: dict | None = None,
                                 model: str | None = None,
                                 audit_shot_indices: "set | None" = None,
                                 reasoning_effort: str | None = None,
                                 verify_only: bool = False,
                                 changed_shots: "set | None" = None,
                                 pending_issues: "list | None" = None) -> str:
    """这次审计**将会发出的那一条请求**的身份（纯函数：不发请求、不读盘、不写盘）.

    既定规则（总计划 §1.3）禁止「同一 revision 反复调用 full audit 博一次偶然 PASS」。
    同一次提交循环里修复被**整轮回退**时，稿件与请求都没变——再 POST 一次就是那条
    被禁止的抽样（2026-10-03 实测：同一次运行内同指纹两次调用，换来 2 条 / 5 条
    两份不同的问题清单，其中一次白花 133.5 秒）。身份必须覆盖进请求的**每一个
    字节**，否则"复用"会变成"拿旧结论给新请求盖章"。
    """
    import hashlib as _hashlib
    import json as _json
    _blob = {
        "params": _audit_request_params(
            model=model,
            reasoning_effort=reasoning_effort,
            audit_shot_indices=audit_shot_indices,
            verify_only=verify_only,
            director_closure=_uses_director_audit(script),
        ),
        "user_prompt": build_audit_prompt(novel_text, plan, script,
                                          audit_focus=audit_focus, metadata=metadata,
                                          audit_shot_indices=audit_shot_indices,
                                          verify_only=verify_only,
                                          changed_shots=changed_shots,
                                          pending_issues=pending_issues),
    }
    return _hashlib.sha256(
        _json.dumps(_blob, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


def content_identity(novel_text: str, plan: dict | None, script: dict, *,
                     audit_focus: list[str] | None = None,
                     metadata: dict | None = None,
                     model: str | None = None) -> str:
    """**内容身份**：与 `run_id` 等运行诊断无关的那条请求的身份（S05）.

    与 `final_audit_request_identity` 的关系：后者就是前者——因为
    `build_audit_prompt` 已经把 `_DIAGNOSTIC_METADATA_KEYS` 从请求字节里剔除。
    单独给出这个名字，是为了让**恢复/复用判定**读的是「内容」而不是「这一次运行」，
    避免调用方把 `run_id` 混进身份后又要自己解释。
    """
    return final_audit_request_identity(
        novel_text, plan, script, audit_focus=audit_focus,
        metadata=metadata, model=model)


# ---------------------------------------------------------------------------
# A3：**有界补全授权元数据**（复核 2026-10-04 决定采用）
# ---------------------------------------------------------------------------
#: `repair_targets` 规则段在审计规则模板里的标题（切段用，**不手抄规则**）
AUDIT_REPAIR_TARGETS_HEADING = "## repair_targets"


def _repair_targets_subschema() -> dict:
    """`repair_targets` 的子 schema——**从 `AUDIT_SCHEMA` 取**，不另抄一份."""
    import copy as _copy
    return _copy.deepcopy(
        AUDIT_SCHEMA["schema"]["properties"]["issues"]["items"]["properties"]["repair_targets"])


def _repair_targets_rule_block() -> str:
    """`repair_targets` 的规则段——**从 `_AUDIT_RULES_TEMPLATE` 里切出来**（单一来源）.

    另抄一份规则的代价这个仓库已经付过（复核之十二：「提示手抄一份、应用器另一份，
    改一处漏一处」）。这里按标题切段，模板改了这里跟着变；`audit_prompt_version()`
    本来就把整份模板算进哈希，旧审计结论照旧自动失效。
    """
    _t = _AUDIT_RULES_TEMPLATE
    _i = _t.find(AUDIT_REPAIR_TARGETS_HEADING)
    if _i < 0:
        return ""
    _j = _t.find(chr(10) + "## ", _i + len(AUDIT_REPAIR_TARGETS_HEADING))
    return _t[_i:_j if _j > 0 else len(_t)].rstrip()


def _target_completion_schema() -> dict:
    return {
        "name": "audit_repair_targets",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "targets": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "issue_index": {
                                "type": "integer",
                                "description": "要补的那条问题的**序号**（见上文列表里的 issue_index）"},
                            "repair_targets": _repair_targets_subschema(),
                        },
                        "required": ["issue_index", "repair_targets"],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["targets"],
            "additionalProperties": False,
        },
    }


def _target_completion_prompt(items: list, *, novel_text: str, plan: dict | None,
                              script: dict) -> str:
    """补全请求：**带上冻结稿与原文**，只问 `repair_targets`.

    复核 2026-10-04 第三轮 P1：此前不带上下文、且把 `evidence` / `minimal_fix` 截到
    200 字 —— 两条**只有后半段修复关系不同**的问题会发出完全相同的请求，生产者无从
    区分该改哪组目标（`minimal_fix` 里"要一起改的另外几处"恰恰长在句尾）。
    现在：完整上下文（与主审计同一份渲染）＋**逐字**问题记录，不截断。
    """
    _lines = [
        "下面是从你上一轮的审计结论里摘出的条目：**问题本身已经确认，不许改写、不许删除、"
        "不许改判严重级别**——它们缺的只是 `repair_targets`（修复侧唯一的授权依据）。",
        "请**只**为每一条补上 `repair_targets`：「要修好这条问题，必须**一起**修改的全部镜头与字段」。",
        "",
        _audit_context_block(novel_text, plan, script),
        "",
        _repair_targets_rule_block(),
        "",
        "## 要补的条目（`issue_index` 是**上面那份「当前分镜」**对应的清单编号）",
    ]
    for _n, _it in enumerate(items, 1):
        _lines.append(
            "%d) issue_index=%d｜code=%s｜shot_id=%s｜frame_id=%s｜field_path=%s"
            % (_n, _it["idx"], _it["code"], _it["shot_id"], _it["frame_id"], _it["field_path"]))
        if _it["evidence"]:
            _lines.append("   evidence：%s" % _it["evidence"])
        if _it["minimal_fix"]:
            _lines.append("   minimal_fix：%s" % _it["minimal_fix"])
        if _it["impact"]:
            _lines.append("   impact：%s" % _it["impact"])
    _lines += [
        "",
        "## 输出格式",
        '{"type": "json_object", "targets": [{"issue_index": %d, "repair_targets": '
        '[{"shot_id": "5", "field_path": "ff_desc"}]}]}' % items[0]["idx"],
        "上文每一条都要出现一次。确实无法确定要改哪个字段时给空数组 `[]`"
        "（那表示这一条本轮不进入定向修复）——**不要**用编造的路径充数，"
        "路径必须落在本稿该镜的真实字段上。",
    ]
    return chr(10).join(_lines)


def _complete_missing_repair_targets(parsed: list, out: list, *, service, model,
                                     timeout_sec: int, deadline_ts, min_useful_sec,
                                     remaining_calls: int, novel_text: str,
                                     plan: dict | None, script: dict,
                                     call_budget=None) -> tuple:
    """给**缺 `repair_targets` 的 blocking 条目**补一次授权元数据；返回说明行（进偏离记录）.

    边界（复核 2026-10-04 决定）：

    - **只补该字段**：命中的 `Issue` 只改 `repair_targets`，`message` / `severity` /
      `code` / `evidence` 一律不动；响应里多出来的东西（新条目、改判）**全部忽略**。
    - **合法 `[]` 保持零授权**：只处理**键缺失或为 `null`** 的条目——模型明确写 `[]`
      是"这条没有明确修复目标"，那是它的结论，不去覆盖。
    - **有界**：一次最多 `AUDIT_TARGET_COMPLETION_MAX` 条；超出部分留给下一轮，
      不为补字段把请求撑大。
    - **共用既有预算与截止**：与审计重采样同一套（`timeout_sec` / `deadline_ts` /
      `min_useful_sec`），**并消耗剩余重试预算**——`remaining_calls <= 0` 就**不发**。
      复核 2026-10-04 第三轮实测：旧写法不看预算，`AUDIT_PARSE_RETRIES=0` 时实际发了
      2 次调用而只报 1 次；补全把"重试预算"这张牌**暗中改大了**。
    - **调用要入账**：返回 `(说明行, 记录 | None)`；记录含序号 / `call_id` / 成败 /
      响应头部与长度 / 用量 / 请求条数与实际补上条数，调用方据此计入 `attempts` 与产物。
      复核 2026-10-04 第四轮：`called` **只在真的发出调用时**为真——请求准备失败记
      `request_failed` 且 `called=False`（**不占预算、不算 attempt**），调用异常记
      `exception` 且 `called=True`；两类都保留原 blocking，绝不虚记一次调用。
    - **失败保留原问题**：调用失败、解析失败、序号越界、形状非法，一律按"没补上"处理，
      原 blocking 原样保留（零授权 ⇒ 与补全之前完全一致），其余合法目标照常修。
    """
    _idx: list = []
    for _i, _rec in enumerate(parsed or []):
        if not isinstance(_rec, dict):
            continue
        if _i >= len(out or []):
            break
        if not str(getattr(out[_i], "severity", "")) == "visual_risk":
            continue                       # 只补 blocking（advisory 不参与提交门）
        if "repair_targets" in _rec and _rec.get("repair_targets") is not None:
            continue                       # 有值（含合法 `[]`）⇒ 是结论，不覆盖
        _idx.append(_i)
    if not _idx:
        return [], None
    _cap = _env_int("AUDIT_TARGET_COMPLETION_MAX", AUDIT_TARGET_COMPLETION_MAX, minimum=0)
    if _cap <= 0:
        return [], None
    if int(remaining_calls or 0) <= 0:
        return (["%d 条 blocking 缺 `repair_targets`，补全**未发起**（重试预算已用尽）"
                 "——这些条目保持零授权" % len(_idx)],
                {"called": False, "skipped": "budget_exhausted",
                 "requested": len(_idx), "filled": 0})
    _skipped = max(0, len(_idx) - _cap)
    _idx = _idx[:_cap]
    _items = [{
        "idx": _n,
        "code": str(parsed[_i].get("code") or ""),
        "shot_id": str(parsed[_i].get("shot_id") or ""),
        "frame_id": str(parsed[_i].get("frame_id") or ""),
        "field_path": str(parsed[_i].get("field_path") or ""),
        "evidence": str(parsed[_i].get("evidence") or ""),
        "minimal_fix": str(parsed[_i].get("minimal_fix") or ""),
        "impact": str(parsed[_i].get("impact") or ""),
    } for _n, _i in enumerate(_idx, 1)]

    import time as _time
    _left = None
    if deadline_ts is not None:
        _left = float(deadline_ts) - _time.time()
        _min_useful = float(min_useful_sec if min_useful_sec is not None
                            else _env_int("AUDIT_MIN_USEFUL_SEC",
                                          AUDIT_MIN_USEFUL_SEC_DEFAULT, minimum=1))
        if _left < _min_useful:
            return (["%d 条 blocking 缺 `repair_targets`，补全未发起（剩余 %.1fs < %.1fs）"
                     "——这些条目保持零授权" % (len(_idx), _left, _min_useful)],
                    {"called": False, "skipped": "deadline",
                     "requested": len(_idx), "filled": 0})
    # 复核 2026-10-04 第四轮 P2：请求**准备**（构造 `TextGenerationRequest`）与**实际调用**
    # 原先挤在同一个 `except` 里，异常一律记 `called=True`——内存故障注入实测：真的只发出
    # 1 次调用，台账报 2 次。`called` 是"这张牌打出去了没有"的唯一凭据（调用方据此
    # `_attempts += 1`、并写进审计台账），必须**紧邻实际调用**置位，两类失败分开记名。
    _base = {"called": False, "requested": len(_idx), "filled": 0}
    try:
        _req = TextGenerationRequest(
            system_prompt=_AUDIT_SYSTEM,
            user_prompt=_target_completion_prompt(_items, novel_text=novel_text,
                                                  plan=plan, script=script),
            max_tokens=AUDIT_TARGET_COMPLETION_MAX_TOKENS,
            temperature=0.0,
            json_schema=_target_completion_schema(),
            model=model,
            timeout_sec=int(min(timeout_sec, _left)) if _left is not None else timeout_sec,
        )
    except Exception as exc:                                     # noqa: BLE001
        return (["%d 条 blocking 缺 `repair_targets`，补全请求准备失败（%s: %s）"
                 "——这些条目保持零授权" % (len(_idx), type(exc).__name__, exc)],
                dict(_base, skipped="request_failed",
                     error="%s: %s" % (type(exc).__name__, exc)))
    if call_budget is not None:
        try:
            call_budget.consume("final_audit", detail="repair_targets_completion")
        except RuntimeError as exc:
            return (["%d 条 blocking 缺 `repair_targets`，补全未发起（总预算耗尽：%s）"
                     "——这些条目保持零授权" % (len(_idx), exc)],
                    dict(_base, skipped="budget_exhausted", error=str(exc)))
    _base["called"] = True                    # 紧邻 `service.generate`：只有真的发出才算打出去
    try:
        _res = service.generate(_req)
    except Exception as exc:                                     # noqa: BLE001
        return (["%d 条 blocking 缺 `repair_targets`，补全调用异常（%s: %s）"
                 "——这些条目保持零授权" % (len(_idx), type(exc).__name__, exc)],
                dict(_base, skipped="exception",
                     error="%s: %s" % (type(exc).__name__, exc)))
    _rec = {"called": True, "requested": len(_idx), "filled": 0,
            "call_id": str(getattr(_res, "call_id", "") or ""),
            "ok": bool(getattr(_res, "success", False)),
            "error": str(getattr(_res, "error", "") or "")[:300],
            "truncated": bool(getattr(_res, "truncated", False)),
            "usage": getattr(_res, "usage", None),
            "_text": str(getattr(_res, "text", "") or "")}
    if not _rec["ok"]:
        return (["%d 条 blocking 缺 `repair_targets`，补全调用失败（%s）"
                 "——这些条目保持零授权" % (len(_idx), _rec["error"][:120])], _rec)
    _root = _audit_root(_rec["_text"])
    _rows = (_root or {}).get("targets") if isinstance(_root, dict) else None
    if not isinstance(_rows, list):
        return (["%d 条 blocking 缺 `repair_targets`，补全响应不可解析"
                 "——这些条目保持零授权" % len(_idx)], _rec)
    _filled = 0
    for _row in _rows:
        if not isinstance(_row, dict):
            continue
        _n = _row.get("issue_index")
        if not isinstance(_n, int) or isinstance(_n, bool) or not 1 <= _n <= len(_idx):
            continue                       # 序号越界/非法 ⇒ 忽略这一行
        _rt = _normalize_repair_targets({"repair_targets": _row.get("repair_targets")})
        if not _rt:
            continue                       # 形状非法或空 ⇒ 不写（保持零授权）
        _target = out[_idx[_n - 1]]
        if getattr(_target, "repair_targets", None):
            continue                       # 已有授权的不覆盖（并发/重复行）
        _target.repair_targets = _rt
        _filled += 1
    _note = ("%d 条 blocking 缺 `repair_targets`——已按 A3 补全 %d 条"
             "（只补该字段，原问题未改写）" % (len(_idx), _filled))
    if _filled < len(_idx):
        _note += "；其余 %d 条保持零授权" % (len(_idx) - _filled)
    if _skipped:
        _note += "；另有 %d 条超出单次上限（%d）未补，原样保留" % (_skipped, _cap)
    _rec["filled"] = _filled
    return [_note], _rec


def run_same_model_audit_with_status(
    novel_text: str,
    plan: dict | None,
    script: dict,
    *,
    model: str | None = None,
    timeout_sec: int = 180,
    audit_focus: list[str] | None = None,
    metadata: dict | None = None,
    deadline_ts: float | None = None,
    min_useful_sec: float | None = None,
    audit_shot_indices: "set | None" = None,
    reasoning_effort: str | None = None,
    verify_only: bool = False,
    changed_shots: "set | None" = None,
    pending_issues: "list | None" = None,
    call_budget=None,
) -> AuditResult:
    """Run audit while preserving failure state for logs and repair acceptance.

    v6.152（A1 边界，2026-09-29 复核）：`deadline_ts` 是**整次审计**（含截断/解析
    重采样）的截止时刻。此前超时只在进入审计前算一次、重采样沿用同一个值——首调
    耗掉时间后，重采样仍能拿到完整上限，「给提交收尾留 60s」形同虚设。现在：
    ①每次**实际发起前**重算可用时间，单次超时取 `min(timeout_sec, 剩余)`；
    ②剩余低于 `min_useful_sec` 时**不发请求**，直接返回 `budget_exhausted`
    （如实失败，而不是发一个注定挤占收尾的短请求）。`deadline_ts=None` = 不设
    截止（无总预算约束的调用方/单测，行为与旧版一致）。"""
    # 审计专用通道（方案 A）：未配置 → provider=None，`create_service()` 仍按
    # 全局 TEXT_PROVIDER 建服务、`req.model` 仍用调用方传来的模型名（零行为变化）。
    # 请求参数**唯一源**在 `_audit_request_params`（与请求身份共用同一份）。
    _params = _audit_request_params(
        model=model,
        reasoning_effort=reasoning_effort,
        audit_shot_indices=audit_shot_indices,
        verify_only=verify_only,
        director_closure=_uses_director_audit(script),
    )
    channel_provider = _params["channel_provider"] or None
    channel_model = _params["channel_model"] or None
    _chan = {"channel_provider": _params["channel_provider"],
             "channel_model": _params["channel_model"]}
    # v6.134.1（审核）：工厂初始化（含 config.validate / provider 注册）此前在
    # 结果处理之外——异常会直接冒出，既不是 request_failed、也不进审计台账，
    # 整轮崩在提交链上。收进来按调用失败处置（提交点 BLOCK 语义不变，台账有据）。
    try:
        service = create_service() if channel_provider is None else create_service(channel_provider)
    except Exception as exc:
        return AuditResult("request_failed", [], f"audit service init failed: {exc}",
                           attempts=1, **_chan)
    import time as _time
    _audit_max_tokens = _params["max_tokens"]
    req = TextGenerationRequest(
        system_prompt=_params["system_prompt"],
        user_prompt=build_audit_prompt(novel_text, plan, script, audit_focus=audit_focus, metadata=metadata,
                                       audit_shot_indices=audit_shot_indices,
                                       verify_only=verify_only,
                                       changed_shots=changed_shots,
                                       pending_issues=pending_issues),
        max_tokens=_audit_max_tokens,
        temperature=_params["temperature"],
        json_schema=_params["schema"],
        model=_params["model"],
        timeout_sec=timeout_sec,
        reasoning_effort=_params["reasoning_effort"],
    )
    # v6.134（2026-09-26 实跑 BLOCK 根因）：`parse_failed` 是**采样噪声**，不是内容结论。
    #   - DeepSeek Responses 的 `text.format` 官方只有 type/name/schema 三字段、没有
    #     strict 开关（2026-09-26 核对 api-docs.deepseek.com/api/create-response），
    #     json_schema 的执行是服务端尽力而为；
    #   - 思考模式下 temperature=0 被 API 静默忽略（deepseek_provider 头注释），
    #     审计每次都是一次重采样；
    #   - 台账实测 19 轮审计 1 轮输出不可解析（2026-09-26 01:02），而同一输入的
    #     最小复现 ok——单次失败不可避免，但提交点此前把它当确定性致命错误直接
    #     BLOCK，整章进欠账台账。
    # 因此对 parse_failed 做**有界重试**（`AUDIT_PARSE_RETRIES`，默认 1 次）：请求
    # 不变、换一次采样。v6.144（2026-09-28）把**截断**并入同一预算——截断同样
    # 取决于采样（思维链长度 7.5k ↔ 32k+），换一次就可能不截断；
    # 而**传输/超时**失败**不**重试（provider 层已尽力，见 `_text_gen.retry_policy`，
    # 上层不得再叠一层）。全部尝试失败仍按原 status 返回——fail-closed 语义不变。
    # `0` 合法（= 关闭重试，与旧版一致）；非法/负数回退默认 1——手误不该把保护关掉
    _parse_retries = _env_int("AUDIT_PARSE_RETRIES", 1, minimum=0)
    _failed_attempts: list = []
    _attempts = 0
    import dataclasses as _dc
    _min_useful = float(min_useful_sec if min_useful_sec is not None
                        else _env_int("AUDIT_MIN_USEFUL_SEC",
                                      AUDIT_MIN_USEFUL_SEC_DEFAULT, minimum=1))
    while True:
        # v6.152（A1 边界）：**每次实际发起前**重算可用时间——截止时刻覆盖整次审计，
        # 而不是只算一次「进审计前的超时」。剩余不足以发起一次有意义的调用时，不发
        # 请求、如实记 `budget_exhausted`（提交点照旧 BLOCK，且不挤占收尾余量）。
        _left = None
        _req = req
        if deadline_ts is not None:
            _left = float(deadline_ts) - _time.time()
            if _left < _min_useful:
                _failed_attempts.append({
                    "attempt": _attempts + 1,
                    "failure": "budget_exhausted",
                    "available_sec": round(_left, 1),
                    "min_useful_sec": _min_useful,
                })
                return AuditResult(
                    "budget_exhausted", [],
                    "总预算不足：本次审计剩余可用 %.1fs < 最小可用 %.0fs —— "
                    "未发出请求（发出也只会挤占提交收尾余量）"
                    % (_left, _min_useful),
                    attempts=_attempts, failed_attempts=_failed_attempts,
                    timing={"server_wait_sec": None, "stream_elapsed_sec": None,
                            "stream_timing_source": "no_request_sent",
                            "provider_timing": None}, **_chan)
            _req = _dc.replace(req, timeout_sec=int(min(timeout_sec, _left)))
        if call_budget is not None:
            try:
                call_budget.consume("final_audit", detail=f"attempt_{_attempts + 1}")
            except RuntimeError as exc:
                _failed_attempts.append({
                    "attempt": _attempts + 1,
                    "failure": "budget_exhausted",
                    "error": str(exc),
                })
                return AuditResult(
                    "budget_exhausted", [], str(exc),
                    attempts=_attempts, failed_attempts=_failed_attempts,
                    timing={"server_wait_sec": None, "stream_elapsed_sec": None,
                            "stream_timing_source": "no_request_sent",
                            "provider_timing": None}, **_chan)
        _attempts += 1
        # v6.134：审计调用自报家门——provider 里是所有调用共用的一句硬编码
        # "生成分镜脚本" 日志，排查时无法从日志区分调用点（2026-09-26 实录）。
        print(f"[AUDIT] 最终语义审计第 {_attempts} 次调用"
              f"（provider={channel_provider or '全局TEXT_PROVIDER'}，"
              f"model={channel_model or model}）")
        # v6.152（复核要求 2）：每次审计都记**耗时 / 输出与思维链 token / 停止依据**。
        # 抬高输出上限后要回答的第一个问题是「64k 能不能在时间预算内跑完」——
        # 没有这一行就只能靠猜（今天三次截断都是事后从 DEBUG 行反推的）。
        _t_call = _time.time()
        try:
            result = service.generate(_req)
        except Exception as exc:
            # v6.134.1（审核）：provider 大多自行捕获异常，但漏网异常同样不得
            # 崩出提交链——按调用失败处置（不重试：异常多为结构性，重试不收敛）。
            return AuditResult("request_failed", [], f"audit call raised: {exc}",
                               attempts=_attempts, failed_attempts=_failed_attempts,
                               timing={"server_wait_sec": round(
                                           _time.time() - _t_call, 3),
                                       "stream_elapsed_sec": None,
                                       "stream_timing_source": "provider_not_instrumented",
                                       "provider_timing": None}, **_chan)
        # v6.118：usage 原样带走（取不到 None），供台账记录实际消耗。
        # 重试后记的是**最后一次**调用的用量；前面各次的用量进 failed_attempts，
        # 合计 = failed_attempts 各次 + 顶层 usage。
        _usage = getattr(result, "usage", None)
        # v6.152（D1）：计量行**成功也要打**——此前它写在 `if not result.success:` 里，
        # 成功的审计一声不响，只能靠 submit/response 两个时间戳反推耗时（run 01 的 144s
        # 就是这么反推的）。失败时它同时是重采样判据的输入，位置不变、只上移。
        _dur = _time.time() - _t_call
        # M04：四项计时里的两项在此落地——客户端等待（`server_wait_sec`）与
        # provider 自报的流式耗时。`stream_elapsed_sec` 只在真正走了 SSE 事件流
        # （trace 里有 `events`）时才有值；非流式 / 未埋点一律 None + 标来源。
        _provider_timing = getattr(result, "timing", None) or {}
        _stream_done = (_provider_timing.get("done_at")
                        if "events" in _provider_timing else None)
        _timing_obs = {
            "server_wait_sec": round(_dur, 3),
            "stream_elapsed_sec": _stream_done,
            "stream_timing_source": ("agent_plan_trace" if _stream_done is not None
                                     else "provider_not_instrumented"),
            "provider_timing": _provider_timing or None,
        }
        _u = _usage or {}
        _out = _u.get("output_tokens") or _u.get("completion_tokens")
        _rsn = _u.get("reasoning_tokens")
        print(f"[AUDIT] 第 {_attempts} 次返回：耗时 {_dur:.1f}s，"
              f"max_completion_tokens={_req.max_tokens or '全局'}，"
              f"timeout={_req.timeout_sec}s（本次可用 "
              + ("不限" if _left is None else "%.1fs" % _left) + "），"
              f"output={_out}（思维链 {_rsn}），"
              f"truncated={bool(getattr(result, 'truncated', False))}，"
              f"success={bool(getattr(result, 'success', False))}")
        if not result.success:
            # v6.144（2026-09-28 跑批实测）：**截断**与「传输/超时失败」是两类，处置不同。
            #   - 截断（`truncated=True`，含「思维链吃光配额、正文为空」）：同请求**换一次
            #     采样就可能不再截断**——实测同一稿的思维链长度在 7.5k ↔ 32k+ 之间波动，
            #     撞顶与否取决于采样。故并入**同一个有界重采样预算**（`AUDIT_PARSE_RETRIES`），
            #     不新开一层、不叠加传输类重试。
            #   - 传输/超时（`truncated=False`）：provider 层已尽力（见 retry_policy），
            #     这里**一次都不重试**，直接按 request_failed 终局。
            _truncated = bool(getattr(result, "truncated", False))
            if _truncated and _attempts <= _parse_retries:
                _failed_attempts.append({
                    "attempt": _attempts,
                    "raw_text_head": str(result.text or "")[:2000],
                    "raw_text_len": len(str(result.text or "")),
                    "usage": _usage,
                    "failure": "truncated",
                })
                # v6.151（实跑根因）：截断的根因是**思维链把 `max_tokens` 吃光**
                # ——实测同一稿两次调用都恰好撞 32000 且正文 0 token、`finish_reason`
                # 都是 length。同请求重采样等于同一枚硬币再抛一次，救不了；改成
                # **换更省的思考档位重采样**（默认 `minimal`：探针实测思维链 ~16.4k，
                # 32000 上限下留得下正文）。不动上限是有意的——抬高上限会把生成时间
                # 拉长，撞上审计自身的超时（超时**不重试**，见 `retry_policy`）。
                # v6.152（复核更正 v6.151）：**换 `reasoning_effort` 在这个通道上改不动
                # 发出的请求**
                # ——provider 把 `low`/`minimal` 都序列化成 `thinking.type=enabled`，
                # 两份 HTTP payload 完全相同（实测首跑两次调用：32,000 全为思维链、
                # 正文为空）。该通道能改变 payload 的思考降档只有「开关思考」，而
                # **关思考的审计质量未验证**（探针：3 次里 2 次首个采样解析失败）。
                # 故改成**给重采样更多输出余量**：`req.max_tokens` 确实进 payload
                # （provider: `max_completion_tokens = req.max_tokens or 全局值`）。
                # 只加在**重采样**上——首跑上限不动，避免把每次审计都拉长撞超时。
                # v6.153（2026-10-03 复核）：**上述「档位改不动 payload」已只对方舟成立**
                # ——provider 现在按**端点**取请求方言，OpenCode Go 端点会真的发出
                # `reasoning_effort`（目录登记 low/high/max），三档不再塌成同一份请求。
                # 但本调用的档位来自 `AUDIT_REASONING_EFFORT=low`，已是该端点**最低登记档**，
                # 「换更省的档位」仍无处可降 ⇒ 截断重采样继续走 `max_tokens`。
                import dataclasses as _dc
                # 默认 **0 = 不抬**：首跑上限已按实测放到 64000（.env
                # `AUDIT_MAX_OUTPUT_TOKENS`），重采样就是「同请求再采一次」。
                # 保留这个 env 是为将来验证过更高上限时留口子。
                _retry_cap = _env_int("AUDIT_TRUNCATION_RETRY_MAX_TOKENS", 0,
                                      minimum=0)
                _bumped = False
                if _retry_cap and _retry_cap > int(_audit_max_tokens or 0):
                    req = _dc.replace(req, max_tokens=_retry_cap)
                    _bumped = True
                req, _fell_back = _escalate_effort_on_retry(req)
                if _fell_back:
                    _failed_attempts[-1]["effort_fallback"] = "low"
                _notes = []
                if _bumped:
                    _notes.append(f"输出上限抬到 {_retry_cap}")
                if _fell_back:
                    _notes.append("思考档位退回 low")
                _note_txt = "，".join(_notes) if _notes else "同请求重采样"
                print(f"[AUDIT] 第 {_attempts} 次审计输出被截断"
                      f"（{str(getattr(result, 'error', '') or '')[:80]}），"
                      f"{_note_txt}"
                      + f"（还剩 {_parse_retries + 1 - _attempts} 次机会）")
                continue
            return AuditResult("truncated" if _truncated else "request_failed", [],
                               str(getattr(result, "error", "") or ""),
                               str(getattr(result, "text", "") or ""), usage=_usage,
                               attempts=_attempts, failed_attempts=_failed_attempts,
                               timing=_timing_obs, **_chan)
        # §14 P2：issues 与身份关系声明**同一次解析**（`_parse_audit_payload`）——
        # 各自再解一遍会出现「一个说 parse_failed、另一个说 ok」的分叉。
        parsed, status, _character_aliases = _parse_audit_payload(result.text)
        if status == "ok":
            break
        if _attempts > _parse_retries:
            return AuditResult(status, [], "audit output is not valid JSON or lacks issues[]",
                               result.text, usage=_usage, attempts=_attempts,
                               failed_attempts=_failed_attempts,
                               timing=_timing_obs, **_chan)
        # v6.134.1（审核）：这一轮是被重试**覆盖**的失败尝试——必须留档，否则
        # 「重试后成功」路径上坏响应与首次用量双双消失（attempts=2 只能说明发生过）。
        # 头部封顶与 main._DIAG_RAW_HEAD_MAX 同值（2000 字符）。
        _text = str(result.text or "")
        req, _fell_back = _escalate_effort_on_retry(req)
        _fa_entry = {
            "attempt": _attempts,
            "raw_text_head": _text[:2000],
            "raw_text_len": len(_text),
            "usage": _usage,
        }
        if _fell_back:
            _fa_entry["effort_fallback"] = "low"
        _failed_attempts.append(_fa_entry)
        _retry_desc = ("思考档位退回 low 重采样重试"
                       if _fell_back else "同请求重采样重试")
        print(f"[AUDIT] 第 {_attempts} 次审计输出不可解析（{status}），"
              f"{_retry_desc}（还剩 {_parse_retries + 1 - _attempts} 次机会）")
    from step01_script_gen.director_closure import normalize_director_closure

    _deviations = _schema_deviations(parsed)
    out: list[Issue] = []
    for d in parsed:
        _rt = _normalize_repair_targets(d)
        sev_raw = str(d.get("severity") or "warning").strip().lower()
        impact_raw = str(d.get("impact") or "").strip().lower()
        # Model occasionally writes "blocking" into impact while leaving
        # severity=warning.  Treat that as blocking; it is not safe to
        # silently downgrade an explicit blocking claim.
        if impact_raw.startswith("blocking") or sev_raw == "blocking":
            severity = "visual_risk"
        else:
            severity = "advisory"
        _sid = d.get("shot_id")
        shot_id = str(_sid).strip() if _sid is not None and str(_sid).strip() else None
        _bare_code = _strip_model_audit_prefix(d.get("code"))
        _impact_raw = d.get("impact")
        _fix_raw = d.get("minimal_fix")
        _raw_msg = str(d.get("message") or "").strip()
        if str(_impact_raw or "").strip() or str(_fix_raw or "").strip() or not _raw_msg:
            _issue_msg = f"{_impact_raw or ''}；建议：{_fix_raw or ''}"
        else:
            _issue_msg = _raw_msg
        out.append(Issue(
            code=f"model_audit_{_bare_code or 'issue'}",
            severity=severity,
            message=_issue_msg,
            shot_id=shot_id,
            frame_id=str(d.get("frame_id") or ""),
            entity_id=str(d.get("entity_id") or ""),
            field_path=str(d.get("field_path") or ""),
            evidence=str(d.get("evidence") or ""),
            repair_targets=_rt,
            repairable=_rt != [],
            closure_condition=(normalize_director_closure(d.get("closure_condition"))
                               if _uses_director_audit(script) else ""),
        ))
    # A3（复核 2026-10-04）：blocking 条目缺 `repair_targets` 时，向**同一个审计者**
    # 追一次**只补这一个字段**的请求——否则整份可用审计会因缺一个字段被判成
    # 「零授权 ⇒ 必然 BLOCK」（章 2 实测：13/13 条缺，其中 5 条 blocking 全零授权，
    # 模型按审计建议做的修改被逐条回填）。
    # 补全与重采样**共用同一份剩余预算**（`_parse_retries + 1` 是本次审计的调用总量）
    _comp_notes, _comp_rec = _complete_missing_repair_targets(
        parsed, out, service=service, model=_params["model"], timeout_sec=timeout_sec,
        deadline_ts=deadline_ts, min_useful_sec=min_useful_sec,
        remaining_calls=max(0, _parse_retries + 1 - _attempts),
        novel_text=novel_text, plan=plan, script=script,
        call_budget=call_budget)
    _deviations.extend(_comp_notes)
    if _comp_rec is not None and _comp_rec.get("called"):
        # **只有真发出去的调用**才计入 attempts（跳过/未发起不算；否则又变成账实不符）
        _attempts += 1
        _comp_rec["attempt"] = _attempts
        if "_text" in _comp_rec:
            _txt = _comp_rec.pop("_text")
            _comp_rec["response_head"] = _txt[:2000]
            _comp_rec["response_len"] = len(_txt)
    return AuditResult("ok", out, schema_deviations=_deviations, usage=_usage,
                       attempts=_attempts, failed_attempts=_failed_attempts,
                       completion=_comp_rec, timing=_timing_obs,
                       character_aliases=_character_aliases, **_chan)


def run_same_model_audit(novel_text: str, plan: dict | None, script: dict,
                         *, model: str | None = None,
                         timeout_sec: int = 180) -> list[Issue]:
    """Backward-compatible list-returning wrapper."""
    return run_same_model_audit_with_status(
        novel_text, plan, script, model=model, timeout_sec=timeout_sec
    ).issues


__all__ = [
    "AUDIT_SCHEMA", "AuditResult", "build_audit_prompt", "content_identity",
    "content_metadata", "resolve_audit_channel",
    "run_same_model_audit", "run_same_model_audit_with_status", "audit_prompt_version",
    "final_audit_request_identity", "parse_audit_payload",
]

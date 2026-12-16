"""分镜/钩子/角色 JSON Schema — 供 DeepSeek Responses API json_schema 结构化输出.

所有 schema 与 step01_script_gen/prompts.py 的 PROMPT_TEMPLATE / HOOK_PROMPT_TEMPLATE /
character_extractor.py 的 CHARACTER_EXTRACTION_PROMPT 输出结构保持一致。
schema 定义逻辑输出契约；JSON 模式下同时作为显式指令，validation 仍须严格校验响应。
"""

# ========================================================================
# 通用小结构
# ========================================================================

# v6.34：kf 时间字段迁移 time_ratio → stage + t_sec
# 6 值精细粒度 stage enum（pre/approach/climax/react/exit/after）；
# t_sec 直写秒数（0 < t_sec < duration_sec），禁止 0-1 比例/除法表达式。
# 旧 time_ratio 字段已彻底删除——LLM 必须用新字段。
_KF_STAGE_DESC = {
    "pre":      "动作前一刻：威胁源潜伏/未察觉/盘坐（潜伏/微澜/未察觉/盘坐/静止/暗流）",
    "approach": "逼近/动作启动：破水/举刀/起身（破水/跃出/逼近/举刀/起身）",
    "climax":   "接触/爆发瞬间：动作最高点（刺入/劈落/相击/砸下/此刻/溅起）",
    "react":    "受击方即时反应：闷哼/后仰/初现血（闷哼/后仰/捂嘴/初现洇痕/刚察觉）",
    "exit":     "施动者退场/离开画面（跃入水中/没入/退入/消失/离去）",
    "after":    "最终结果态：余波/收束/定格（已倒/仰卧/洇痕扩大/只剩涟漪/余波）",
}
_KEYFRAME = {
    "type": "object",
    "properties": {
        "desc": {
            "type": "string",
            "description": "单帧静态画面描述（规则16.2 禁止动作链；每个元素必须能在物理上同瞬间发生）",
        },
        "stage": {
            "type": "string",
            "enum": list(_KF_STAGE_DESC.keys()),
            "description": "kf 语义阶段：" + "；".join(f"{k}={v}" for k, v in _KF_STAGE_DESC.items()),
        },
        "t_sec": {
            "type": "number",
            "minimum": 0.05,
            "maximum": 8.0,
            "description": "kf 物理时刻（秒，0 < t_sec ≤ 8.0）",
        },
    },
    "required": ["desc", "stage", "t_sec"],
    "additionalProperties": False,
}

# v6.57+：per-frame 出镜表（事实源唯一化第一步）
# 替代 v6.35 char_layout 单一站位表：spec 逐帧独立，因为 lf 角色可能与 ff 不同
# （威胁源入水/受害方倒下），per-frame 才能正确表达，治 lf 互斥 + kf 全用 ff+lf
# 拼接的结构性必败。
# on_screen=false 是 lf 互斥根因的字段化方案：QC 期望人数 = on_screen 计数，
# 散文「已没入水中」无需被启发式窗口匹配破译。
_FRAME_SPEC_ITEM = {
    "type": "object",
    "properties": {
        "name": {
            "type": "string",
            "description": "角色名（与 characters.identifier 一致）；空镜/无角色填「空镜」",
        },
        "on_screen": {
            "type": "boolean",
            "description": "本帧是否在场。false=本帧已退场（例：lf「神秘人已没入水中」），治 lf 互斥",
        },
        "position": {
            "type": "string",
            "description": "画面位置：画左/画右/画中/前景/中景/后景，可组合（如 画左前景）",
        },
        "pose": {
            "type": "string",
            "description": "本帧姿态（≤15字）：盘坐/潜伏/仰卧/半身出水/站立/跃入水中/...；空镜填空串",
        },
        "gaze_target": {
            "type": "string",
            "description": "视线目标（角色名 / 画左 / 画右 / 画上 / 画下 / 无）；无视线角色填「无」",
        },
        "props": {
            "type": "array",
            "items": {"type": "string"},
            "description": "本帧持有/身边的道具列表（匕首/酒壶/灯盏/竹箫...）；空填 []",
        },
        # S02 跨镜空间契约（可选字段；空间契约 version=1 的脚本必须逐条填 presence）
        "presence": {
            "type": "string",
            "enum": ["present", "absent", "unknown"],
            "description": "人物是否仍位于所声明的空间内（在场，不等于出镜）。absent=已离开该空间",
        },
        "visibility_reason": {
            "type": "string",
            "enum": ["outside_frame", "occluded", "unknown"],
            "description": "在场但本帧不可见时的原因：outside_frame=画外，occluded=被遮挡（须填 occluded_by）",
        },
        "occluded_by": {
            "type": "string",
            "description": "遮挡来源（物件或人物名）；visibility_reason=occluded 时必填",
        },
        "support": {
            "type": "object",
            "properties": {
                "id": {"type": "string", "description": "空间实例 id（spatial_contract.spaces 中登记）"},
                "region_id": {"type": "string", "description": "区域 id（属于该空间实例）"},
                "kind": {"type": "string", "description": "承载面类别（展示用）"},
                "surface": {"type": "string", "description": "承载面描述（展示用）"},
            },
            "additionalProperties": False,
            "description": "人物所在承载面；id/region_id 用于空间身份与取景判定",
        },
    },
    "required": ["name", "on_screen", "position", "pose", "gaze_target", "props"],
    "additionalProperties": False,
}

_FRAME_LAYOUTS = {
    "type": "object",
    "properties": {
        "ff": {
            "type": "array",
            "items": _FRAME_SPEC_ITEM,
            "description": "首帧出镜表（per-frame spec 事实源，pre-state 时刻）",
        },
        "lf": {
            "type": "array",
            "items": _FRAME_SPEC_ITEM,
            "description": "尾帧出镜表（per-frame spec 事实源，post-state 时刻，可与 ff 角色不同）",
        },
        "kfs": {
            "type": "array",
            "items": {
                "type": "array",
                "items": _FRAME_SPEC_ITEM,
            },
            "description": "关键帧出镜表（与 shot.keyframes 顺序一一对应，每个 kf 一项出镜表）",
        },
    },
    "required": ["ff", "lf", "kfs"],
    "additionalProperties": False,
}

# S02 跨镜空间契约（镜级，可选；空间契约 version=1 的脚本才会检查这些字段）
def _spatial_frame_buckets(items, description):
    frame = {"type": "array", "items": items}
    return {
        "type": "object",
        "description": description,
        "properties": {"ff": frame, "lf": frame, "kfs": {"type": "array", "items": frame}},
        "additionalProperties": False,
    }


_FRAME_PROP_STATE = {
    "type": "object",
    "properties": {
        "id": {"type": "string", "description": "稳定道具实例 id；沿同一事件链不更换"},
        "state": {"type": "string", "enum": ["held", "placed", "lost", "altered"]},
        "holder": {"type": "string"},
        "space_id": {"type": "string"},
        "region_id": {"type": "string"},
        "appearance": {"type": "string"},
        "event": {"type": "string", "description": "道具状态发生变化的已知剧情依据"},
    },
    "required": ["id", "state"],
    "additionalProperties": False,
}


_SPATIAL_SHOT_PROPS = {
    "frame_assets": _spatial_frame_buckets({"type": "string"}, "各帧独立入镜的已登记空间实例 id；含空载具"),
    "frame_prop_states": _spatial_frame_buckets(_FRAME_PROP_STATE, "各帧关键道具的持续状态、承载位置与变更依据"),
    "spatial_continuity": {
        "type": "object",
        "properties": {
            "mode": {"type": "string", "enum": ["continuous", "reset"],
                     "description": "continuous=与前序镜头同一空间状态延续；reset=断开（时间跳跃/回忆/转场）"},
            "prev_shot": {"type": "integer", "description": "前序镜头的 index（continuous 必填）"},
            "basis": {"type": "string", "description": "reset 的断开依据（必填）"},
        },
        "additionalProperties": False,
        "description": "与前序镜头的空间连续关系；不因镜号相邻就假定连续",
    },
    "frame_coverage": {
        "type": "object",
        "properties": {
            "ff": {"type": "object", "description": "首帧取景覆盖：{coverage, space_id, included_regions, excluded_regions}"},
            "lf": {"type": "object", "description": "尾帧取景覆盖"},
            "kfs": {"type": "array", "items": {"type": "object"}, "description": "与 keyframes 顺序一一对应的取景覆盖"},
        },
        "additionalProperties": False,
        "description": "各帧覆盖空间的哪些区域；coverage=full|partial|unknown",
    },
    "spatial_transitions": {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "人物名（与 frame_layouts 一致）"},
                "start": {"type": "string", "description": "起始帧：prev（前序镜头末帧）/ff / kf{i} / lf"},
                "end": {"type": "string", "description": "结束帧，须晚于 start"},
                "from": {"type": "string", "description": "start 帧的状态：absent 或 空间实例:区域"},
                "to": {"type": "string", "description": "end 帧的状态：absent 或 空间实例:区域"},
                "event": {"type": "string", "description": "情节依据（动作或原因），须与原文事件对应"},
            },
            "required": ["name", "start", "end", "from", "to", "event"],
            "additionalProperties": False,
        },
        "description": "人物在空间状态上的改变（进入、离开、换区域或空间实例）的记录",
    },
}

# ========================================================================
# 镜头 shot
# ========================================================================

# ===========================================================================
# v6.77（第二阶段）：结构化事件表 temporal_plan
#
# 目标：把「时间」从自由文本 motion_desc 提升为结构化事实——每个事件有明确的
# 起止秒数与出处，KF 可按事件身份归属，而不是反复用正则猜。
#
# 迁移策略（决定 1，2026-09-20）：**目标必填，当前过渡态先保持可选且只读**，
# 切换必须按依赖顺序发布——先补全整镜覆盖/连续性/grounding/motion 一致性校验
# （发现 10），再把 canonical plan 纳入 script/per-shot revision 并升级规则版本
# （发现 11），然后所有结构消费者只读同一个已验证 plan，最后才同时把
# `_SHOT`/`_HOOK`/replacement schema 改为 required（旧缓存统一失效）。
# 过渡态下该字段**只参与审计与对比统计**：不得驱动拆镜、合并、duration 或 KF 写入。
# 见 docs/step01-temporal-writers-implementation-review-2026-09-19.md 决定 1。
#
# `event_id` 由管线按镜头 index 确定性分配（`<index>_e<n>`），不由模型产出——
# 避免模型自造 id 冲突或与镜头对不上号。
# ===========================================================================
_TEMPORAL_EVENT = {
    "type": "object",
    "properties": {
        "start_sec": {"type": "number", "minimum": 0},
        "end_sec": {"type": "number", "minimum": 0},
        "description": {
            "type": "string",
            "description": "该时段发生的事件（动词+主体+方向），与 motion_desc 对应段一致",
        },
        "source_quote": {
            "type": "string",
            "description": "该事件在原文中的出处短句；原文无对应句时为空字符串",
        },
    },
    "required": ["start_sec", "end_sec", "description", "source_quote"],
    "additionalProperties": False,
}

_TEMPORAL_PLAN = {
    "type": "object",
    "properties": {
        "events": {
            "type": "array",
            "description": (
                "本镜的事件表，**按时间升序、首尾相接、覆盖 (0, duration]**；"
                "通常 2-4 个事件。start_sec/end_sec 必须落在镜头时长内。"
                "与 motion_desc 的分段一一对应。"
            ),
            "items": _TEMPORAL_EVENT,
        },
    },
    "required": ["events"],
    "additionalProperties": False,
}


# v6.138 事件履约声明：本镜承载的节拍(B)/台词(D)序号（编号见「生成执行契约」块；
# 判据在 plan_feasibility.check_event_contract——覆盖/顺序/越界确定性核验）
_PLAN_REFS = {
    "type": "object",
    "description": "事件履约声明：beats=本镜承载的节拍编号 B1..Bn（生成执行契约第四节），"
                   "lines=本镜台词对应的选用台词编号（第一节）；纯过渡镜写空数组",
    "properties": {
        "beats": {"type": "array", "items": {"type": "integer", "minimum": 1}},
        "lines": {"type": "array", "items": {"type": "integer", "minimum": 1}},
    },
    "required": ["beats", "lines"],
    "additionalProperties": False,
}

# v7（S03 发声契约 `speech_execution.v1`）：镜头发声窗口与占嘴区间。
# **可选**——旧入口/旧缓存保持可读；"出声镜头必须带窗口"由代码门判
# （`shared.speech_execution.resolve_speech_execution`），不靠 schema 必填。
_SPEECH_WINDOW = {
    "type": "object",
    "properties": {
        "voice_ref": {
            "type": "string",
            "description": "声音引用 D<n>/N<n>（「生成执行契约」第七节的逐声音编号）",
        },
        "text_span": {
            "type": "array",
            "items": {"type": "integer"},
            "minItems": 2,
            "maxItems": 2,
            "description": "**这条声音文本内**的 code point 半开区间 [start, end)，不是 narration_segment 里的位置",
        },
        "start_sec": {"type": "number", "minimum": 0,
                      "description": "镜头局部起始秒（半开区间左端）"},
        "end_sec": {"type": "number", "minimum": 0,
                    "description": "镜头局部结束秒（半开区间右端，必须晚于 start_sec）"},
        "speaker_visibility": {
            "type": "string",
            "enum": ["on_screen", "off_screen", "unknown"],
            "description": "这条声音的说话人在本镜画内/画外",
        },
        "mouth_visibility": {
            "type": "string",
            "enum": ["visible", "obscured", "out_of_frame", "unknown"],
            "description": "本镜里说话人嘴部是否可见",
        },
        "sync_requirement": {
            "type": "string",
            "enum": ["none", "performance", "precise"],
            "description": "口型同步要求；心声/旁白必须是 none",
        },
    },
    "required": ["voice_ref", "text_span", "start_sec", "end_sec",
                 "speaker_visibility", "mouth_visibility", "sync_requirement"],
    "additionalProperties": False,
}

_SPEECH_MOUTH_BLOCK = {
    "type": "object",
    "properties": {
        "actor": {"type": "string", "description": "不能实际说话的角色名（与 characters 一致）"},
        "start_sec": {"type": "number", "minimum": 0},
        "end_sec": {"type": "number", "minimum": 0},
        "reason": {"type": "string", "description": "占嘴动作依据（饮水/进食/吹奏…）"},
    },
    "required": ["actor", "start_sec", "end_sec", "reason"],
    "additionalProperties": False,
}

_SPEECH_SHOT = {
    "type": "object",
    "properties": {
        "windows": {
            "type": "array",
            "items": _SPEECH_WINDOW,
            "description": "本镜的开口区间（出声镜头必填；无声音给空数组）",
        },
        "mouth_blocks": {
            "type": "array",
            "items": _SPEECH_MOUTH_BLOCK,
            "description": "本镜里角色不能实际说话的区间（无占嘴动作给空数组）",
        },
    },
    "required": ["windows", "mouth_blocks"],
    "additionalProperties": False,
}

_SHOT = {
    "type": "object",
    "properties": {
        "index": {"type": "integer"},
        # S03：发声契约（可选；出声镜头由代码门要求带 windows）
        "speech": _SPEECH_SHOT,
        "plan_refs": _PLAN_REFS,
        "narration_segment": {
            "type": "string",
            "description": "人物对话原文，格式「说话人道：台词」；无对白为空字符串",
        },
        "subtitle": {"type": "string", "description": "画面上显示的字幕，与 narration_segment 相同"},
        "scene": {"type": "string", "description": "场景名称"},
        "location": {"type": "string", "description": "物理地点"},
        "main_subject": {"type": "string", "description": "画面主体"},
        "core_keywords": {"type": "array", "items": {"type": "string"}},
        "prompt": {"type": "string"},
        "motion_desc": {"type": "string"},
        "visual_pair_contract": {
            "type": "object",
            "properties": {
                "motion_required": {"type": "boolean", "description": "只有首尾必须表现可见的状态差时才标 true；不凭中段动作或画外声音标记。"},
            },
            "required": ["motion_required"],
            "additionalProperties": False,
        },
        "ff_desc": {"type": "string", "description": "定格在本镜第一个动作开始前的可观察状态。不要在首帧提前写本镜动作的过程或结果；允许保留此前已经成立的状态。多人视线给出实际焦点。用短句表达出镜主体、方位和必要可见信息，普通镜头不超过120字。"},
        "lf_desc": {"type": "string", "description": "尾帧静态画面描述"},
        "context_bridge": {"type": "string"},
        "audio_cue": {"type": "string"},
        "fx_effect": {"type": "string"},
        "color_tone": {"type": "string"},
        "time_of_day": {
            "type": "string",
            "enum": ["day", "dusk", "night"],
            "description": "物理时段（day=白天, dusk=黄昏, night=深夜/夜晚），与局部灯光色 color_tone 解耦",
        },
        "cam_idx": {"type": "integer"},
        "clip_transition": {"type": "string"},
        "duration": {
            "type": "number",
            "description": "LLM 预估时长（秒），仅作参考",
        },
        "duration_sec": {
            "type": "number",
            "description": "本镜头视频目标时长（秒）——由 step01 timecode 权威计算，视频生成以它为准；剥离 TTS 后由它驱动时长",
        },
        "variation_type": {"type": "string", "enum": ["small", "large"]},
        "keyframes": {"type": "array", "items": _KEYFRAME},
        "temporal_plan": _TEMPORAL_PLAN,
        # v6.21：人物朝向（镜头组接规则33，可选——同场景连续镜头朝向一致性校验用）
        "subject_direction": {"type": "string", "description": "人物朝向（左/右/面向镜头/背对），可选；同场景相邻镜头朝向不应翻转"},
        # v6.57+：per-frame spec 事实源（必填；QC + prompt 组装均走它，逐帧独立出镜表）。
        # 替代 v6.35 char_layout 单一站位表（已从 schema 移除，旧章数据由 accessor 降级）。
        "frame_layouts": _FRAME_LAYOUTS,
        **_SPATIAL_SHOT_PROPS,
    },
    "required": [
        "index", "plan_refs", "narration_segment", "subtitle", "scene", "location",
        "main_subject", "core_keywords", "prompt", "motion_desc",
        "ff_desc", "lf_desc", "context_bridge", "audio_cue", "fx_effect",
        "color_tone", "time_of_day", "cam_idx", "clip_transition", "duration",
        "variation_type", "keyframes", "frame_layouts",
    ],
    "additionalProperties": False,
}

# ========================================================================
# 钩子分镜 hook
# ========================================================================

_HOOK = {
    "type": "object",
    "properties": {
        "index": {"type": "integer"},
        "narration_segment": {"type": "string"},
        "subtitle": {"type": "string"},
        "scene": {"type": "string"},
        "location": {"type": "string"},
        "main_subject": {"type": "string"},
        "core_keywords": {"type": "array", "items": {"type": "string"}},
        "fx_effect": {"type": "string"},
        "audio_cue": {"type": "string"},
        "mask_area": {"type": "string"},
        "color_tone": {"type": "string"},
        "time_of_day": {
            "type": "string",
            "enum": ["day", "dusk", "night"],
            "description": "物理时段（day=白天, dusk=黄昏, night=深夜/夜晚），与局部灯光色 color_tone 解耦",
        },
        "clip_transition": {"type": "string"},
        "cam_idx": {"type": "integer"},
        "variation_type": {"type": "string"},
        "duration": {
            "type": "number",
            "description": "LLM 预估时长（秒），仅作参考",
        },
        "duration_sec": {
            "type": "number",
            "description": "本镜头视频目标时长（秒）——由 step01 timecode 权威计算，视频生成以它为准",
        },
        "keyframes": {"type": "array", "items": _KEYFRAME},
        "temporal_plan": _TEMPORAL_PLAN,
        "ff_desc": {"type": "string", "description": "钩子首帧静态画面描述。必须定格在 motion 第一个动作的「前一刻」（动作尚未发生），禁止动作进行态（破水而出/正在刺向/张嘴尖叫）；破水而出→潜伏水下/水面微澜、刺向→刀尖抵近/即将触及、尖叫→张嘴欲呼；禁止时间推进/多动作堆叠、禁止完成态动词（已刺中/倒地）；多人视线用画左/画右锚定并汇聚到同一焦点。用短句动词前置，钩子 ≤160 字符；只删冗余不删角色/前一刻/明确朝向/服装色。"},
        "lf_desc": {"type": "string"},
        "motion_desc": {"type": "string"},
        "context_bridge": {"type": "string"},
        "prompt": {"type": "string"},
        # v6.57+：per-frame spec 事实源（必填；QC + prompt 组装均走它，逐帧独立出镜表）。
        # 替代 Plan A char_layout（已从 schema 移除，旧章数据由 accessor 降级）。
        "frame_layouts": _FRAME_LAYOUTS,
        **_SPATIAL_SHOT_PROPS,
    },
    "required": [
        "index", "narration_segment", "subtitle", "scene", "location",
        "main_subject", "core_keywords", "fx_effect", "audio_cue",
        "mask_area", "color_tone", "time_of_day", "clip_transition", "cam_idx",
        "variation_type", "duration", "keyframes",
        "ff_desc", "lf_desc", "motion_desc",
        "context_bridge", "prompt", "frame_layouts",
    ],
    "additionalProperties": False,
}

# ========================================================================
# 角色提取
# ========================================================================

_ADDRESS_FORM = {
    "type": "object",
    "properties": {
        "term": {"type": "string"},
        "by": {"type": "string"},
        "context": {"type": "string"},
    },
    "required": ["term", "by", "context"],
    "additionalProperties": False,
}

_CHARACTER = {
    "type": "object",
    "properties": {
        "identifier": {"type": "string"},
        "gender": {"type": "string", "enum": ["male", "female"]},
        "age_range": {"type": "string", "enum": ["young", "middle", "old"]},
        "static_features": {"type": "string"},
        "dynamic_features": {"type": "string"},
        "address_forms": {"type": "array", "items": _ADDRESS_FORM},
        "is_visible": {"type": "boolean"},
        "is_new": {"type": "boolean"},
    },
    "required": [
        "identifier", "gender", "age_range",
        "static_features", "dynamic_features", "address_forms",
        "is_visible", "is_new",
    ],
    "additionalProperties": False,
}

# ========================================================================
# 顶层 schema
# ========================================================================

SCRIPT_SCHEMA = {
    "name": "storyboard_script",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {
            "title": {"type": "string"},
            "shot_count": {"type": "integer"},
            "characters": {
                "type": "array",
                "items": _CHARACTER,
            },
            "shots": {
                "type": "array",
                "items": _SHOT,
            },
            "hook": {"anyOf": [{"type": "object", "properties": _HOOK["properties"], "required": _HOOK["required"], "additionalProperties": False}, {"type": "null"}]},
            # v6.21：战场分层字段（仅大战场镜头输出，普通镜头省略）
            "scene_layer": {"type": "string", "description": "战场镜头分层（hero_layer英雄层/near_action近景动作层/mid_queue中景队列层/far_density远景密度层），非战场镜头省略"},
            "world_dna": {
                "type": "object",
                "description": "战场世界观恒定参数（同一战役全部镜头共用，禁止乱跳）",
                "properties": {
                    "terrain": {"type": "string", "description": "地形建筑（城墙/滩涂/营寨结构固定）"},
                    "lighting": {"type": "string", "description": "光照（太阳方位/阴影投射方向固定）"},
                    "atmosphere": {"type": "string", "description": "环境氛围（烟尘颜色/雾气浓度）"},
                    "scale_anchor": {"type": "string", "description": "尺度锚点（城门/战车/战马，约束士兵大小防透视崩坏）"},
                },
                "additionalProperties": False,
            },
            "battle_asset_group": {"type": "string", "description": "战场资产组ID（复用预制盾牌/头盔/旗帜资产，禁止自由随机设计军备）"},
            "props": {
                "type": "array",
                "description": "道具物理实例登记；同名不同件使用不同 ID，帧状态引用该 ID。",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string", "minLength": 1},
                        "name": {"type": "string", "minLength": 1},
                        "aliases": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["id", "name"],
                    "additionalProperties": False,
                },
            },
            # S02 跨镜空间契约（根级，可选）：空间实例登记。version=1 才启用 presence 口径。
            "spatial_contract": {
                "type": "object",
                "properties": {
                    "version": {"type": "integer", "enum": [1]},
                    "spaces": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "id": {"type": "string", "description": "空间实例 id（同类空间也须各自唯一）"},
                                "name": {"type": "string", "description": "空间名称（来自原文）"},
                                "scene_object": {"type": "string", "description": "对应 scene_objects 中的条目名（可选）"},
                                "kind": {"type": "string", "enum": ["vehicle", "area", "support"],
                                         "description": "空间实例类型；没有绑定资产类别时仍可声明载具。"},
                                "reference": {"type": "string", "enum": ["required", "preferred", "text_only"],
                                              "description": "空间参考策略：required 缺失阻断、preferred 缺失降级、text_only 不取图（缺省 preferred）"},
                                "regions": {
                                    "type": "array",
                                    "items": {
                                        "type": "object",
                                        "properties": {
                                            "id": {"type": "string"},
                                            "name": {"type": "string", "description": "区域名称（来自原文）"},
                                        },
                                        "required": ["id", "name"],
                                        "additionalProperties": False,
                                    },
                                },
                            },
                            "required": ["id", "name", "regions"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["version", "spaces"],
                "additionalProperties": False,
                "description": "跨镜空间契约：登记本章的空间实例与区域。缺省表示旧格式，不推定空间关系已验证",
            },
        },
        "required": ["title", "characters", "shots"],
        "additionalProperties": False,
    },
}

HOOK_SCHEMA = {
    "name": "hook_shot",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {
            "hook": _HOOK,
        },
        "required": ["hook"],
        "additionalProperties": False,
    },
}

_EXTRACTED_CHARACTER = {
    "type": "object",
    "properties": {
        **_CHARACTER["properties"],
        "revealed_from": {"type": "string"},
    },
    "required": [*_CHARACTER["required"], "revealed_from"],
    "additionalProperties": False,
}

CHARACTERS_SCHEMA = {
    "name": "characters",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {
            "characters": {
                "type": "array",
                "items": _EXTRACTED_CHARACTER,
            },
        },
        "required": ["characters"],
        "additionalProperties": False,
    },
}

# ========================================================================
# 章节场景分析（shared/chapter_reader.py _analyze_chapter_scenes）
# ========================================================================

SCENE_ANALYSIS_SCHEMA = {
    "name": "scene_analysis",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {
            "main_scenes": {
                "type": "array",
                "items": {"type": "string"},
                "description": "主线场景描述",
            },
            "main_characters": {
                "type": "array",
                "items": {"type": "string"},
                "description": "主要人物",
            },
            "filtered_sections": {
                "type": "array",
                "items": {"type": "integer"},
                "description": "需要过滤的节索引（与主线无关的回忆、插叙）",
            },
            "reason": {
                "type": "string",
                "description": "分析理由",
            },
        },
        "required": ["main_scenes", "main_characters", "filtered_sections", "reason"],
        "additionalProperties": False,
    },
}

# ========================================================================
# 场景物体尺寸提取（step01_script_gen/object_extractor.py）
# ========================================================================

_SCENE_OBJECT = {
    "type": "object",
    "properties": {
        "identifier": {
            "type": "string",
            "description": "物体名称（跨章节保持一致，如：<地点A>的<载具>、<材质>马车）",
        },
        "category": {
            "type": "string",
            "description": "物体类别（如：船、车、轿、厅堂、院落）",
        },
        "subtype": {
            "type": "string",
            "description": "形制（如：窄身无篷舴艋舟、四轮马车）",
        },
        "length_m": {
            "type": "number",
            "description": "总长（米），由原文空间线索推导",
        },
        "width_m": {
            "type": "number",
            "description": "最大宽度（米）",
        },
        "height_m": {
            "type": "number",
            "description": "舱面高度/船舷高度（米）；无高度意义物体可填 0",
        },
        "capacity": {
            "type": "string",
            "description": "可容人数与装载（如：可容3-4人+炭炉酒菜）",
        },
        "structure": {
            "type": "string",
            "description": "内部结构分区（如：船头/中舱/船梢三段；船头可坐、中舱敞舱可站立烹煮、船梢收窄）",
        },
        "consistent_terms": {
            "type": "array",
            "items": {"type": "string"},
            "description": "跨镜头统一称呼（如：[\"这条舴艋舟\", \"窄身小舟\"]，全脚本必须用同一规格词）",
        },
        "size_reasoning": {
            "type": "string",
            "description": "尺寸推导依据（原文哪些线索→如何排除过小/过大）",
        },
        "is_new": {
            "type": "boolean",
            "description": "是否不在已知物体库中",
        },
    },
    "required": [
        "identifier", "category", "subtype", "length_m", "width_m",
        "height_m", "capacity", "structure", "consistent_terms",
        "size_reasoning", "is_new",
    ],
    "additionalProperties": False,
}

SCENE_OBJECTS_SCHEMA = {
    "name": "scene_objects",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {
            "scene_objects": {
                "type": "array",
                "items": _SCENE_OBJECT,
            },
        },
        "required": ["scene_objects"],
        "additionalProperties": False,
    },
}

# ========================================================================
# 场景资产提取（step01_script_gen/asset_extractor.py）
# 方法论：大场景建立镜头锁定地理/时间/天气色调，近景功能场景从其派生。
# 与 SCENE_OBJECTS_SCHEMA 的分工：后者锚定空间物体的尺寸/容量（文字），
# 本 schema 锚定场景的建立镜头/近景镜头描述（供资产生成图 + r2v 场景参考）。
# ========================================================================

_SCENE_ASSET = {
    "type": "object",
    "properties": {
        "identifier": {
            "type": "string",
            "description": "场景名称（跨章节保持一致，如：<地点A>的<载具/场所>、<宅院B>大门）",
        },
        "location": {
            "type": "string",
            "description": "物理地点（如：<地点A>的<标志物>旁、<宅院B>大门外）",
        },
        "time_of_day": {
            "type": "string",
            "description": "主要时间段（如：初秋上午、黄昏、夜晚）",
        },
        "weather": {
            "type": "string",
            "description": "天气状态（如：轻薄云层、月光晴朗）",
        },
        "color_tone": {
            "type": "string",
            "description": "整体色调（如：自然温暖朴素、冷蓝夜色）",
        },
        "wide_desc": {
            "type": "string",
            "description": "大场景建立镜头描述：地理环境/空间关系/季节光线/年代风格，画面中不得出现人物",
        },
        "near_desc": {
            "type": "string",
            "description": "近景功能场景描述：同一地点的内部/近景，与大场景保持季节/光线/年代/风格一致，画面中不得出现人物",
        },
        "consistent_terms": {
            "type": "array",
            "items": {"type": "string"},
            "description": "跨镜头统一称呼（如：[\"<地点A>的<标志物>旁\", \"<简称>\"]）",
        },
        "is_new": {
            "type": "boolean",
            "description": "是否不在已知场景库中",
        },
    },
    "required": [
        "identifier", "location", "time_of_day", "weather", "color_tone",
        "wide_desc", "near_desc", "consistent_terms", "is_new",
    ],
    "additionalProperties": False,
}

SCENE_ASSETS_SCHEMA = {
    "name": "scene_assets",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {
            "scene_assets": {
                "type": "array",
                "items": _SCENE_ASSET,
            },
        },
        "required": ["scene_assets"],
        "additionalProperties": False,
    },
}

# ========================================================================
# 道具资产提取（step01_script_gen/asset_extractor.py）
# 方法论：剧本核心道具 → 独立棚拍白底资产图，为后续贴图与视频生成提供稳定基础。
# ========================================================================

_PROP = {
    "type": "object",
    "properties": {
        "identifier": {
            "type": "string",
            "description": "道具名称（跨章节保持一致，如：竹编背篓、青石马车）",
        },
        "category": {
            "type": "string",
            "description": "道具类别（如：背具、武器、器物、交通工具）",
        },
        "appearance": {
            "type": "string",
            "description": "外观描述：材质/颜色/结构/尺寸/使用痕迹/装饰，供资产生成图与跨章一致性引用",
        },
        "consistent_terms": {
            "type": "array",
            "items": {"type": "string"},
            "description": "跨镜头统一称呼",
        },
        "is_new": {
            "type": "boolean",
            "description": "是否不在已知道具库中",
        },
    },
    "required": [
        "identifier", "category", "appearance", "consistent_terms", "is_new",
    ],
    "additionalProperties": False,
}

PROPS_SCHEMA = {
    "name": "props",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {
            "props": {
                "type": "array",
                "items": _PROP,
            },
        },
        "required": ["props"],
        "additionalProperties": False,
    },
}


# ========================================================================
# 章节大纲（step01_script_gen/outline.py，ShortVideoDirector director-outline 吸收）
# ========================================================================

OUTLINE_SCHEMA = {
    "name": "chapter_outline",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {
            "main_events": {
                "type": "array",
                "items": {"type": "string"},
                "description": "本章主要事件（按时间顺序，3-6个，覆盖全章）",
            },
            "characters": {
                "type": "array",
                "items": {"type": "string"},
                "description": "出场角色列表",
            },
            "emotional_arc": {
                "type": "string",
                "description": "本章情绪弧线（如：平静→惊疑→爆发→余波）",
            },
            "climax": {
                "type": "string",
                "description": "本章高潮事件（冲突/转折点）",
            },
            "end_hook": {
                "type": "string",
                "description": "结尾钩子（吸引观众看下一集）",
            },
            "hook_spoken": {
                "type": "array",
                "items": {"type": "string"},
                "description": "钩子里**必须由角色说出口**的台词，逐字抄自原文，"
                               "必须是 dialogue_lines 的子集（整句，不许只留开头）；"
                               "只是被提到的引文、旁白、纯画面钩子都给空数组",
            },
            "hook_carrier": {
                "type": "string",
                "description": "`hook_spoken` 里每一句的承载节拍，形如 B9/台词4，"
                               "多句用「；」分隔（声明的节拍必须自己标着同一个载体）；"
                               "没有 hook_spoken（纯画面钩子）时留空串",
            },
            "key_scenes": {
                "type": "array",
                "items": {"type": "string"},
                "description": "需要重点刻画的关键场景",
            },
            "required_facts": {
                "type": "array",
                "items": {"type": "string"},
                "description": "必须保留的剧情事实，每条包含：事实｜原文证据：“原文原句”｜"
                               "承载：B节拍号/台词k（由第 k 句选用台词说出口）、"
                               "B节拍号/画面（由该节拍的画面演出）或 "
                               "B节拍号/旁白k（由第 k 条图外旁白讲出来）",
            },
            "background_facts": {
                "type": "array",
                "items": {"type": "string"},
                "description": "（可选）背景档必保留事实的**编号**列表（如 [\"f02\",\"f03\"]，"
                               "按 required_facts 的顺序编号 f01/f02/…）。只收**不承担"
                               "主线因果解释责任**的纯背景事实（人物过往履历、身世细节——"
                               "观众不知道也不影响看懂本集因果）。背景档事实表达不完整"
                               "（partial）时放行、不再占用修复额度；主线因果事实"
                               "（身份揭示、动作因果、结局走向）**不许**列入。"
                               "缺省全部按主线档从严核验。",
            },
            "causal_chain": {
                "type": "array",
                "items": {"type": "string"},
                "description": "起因→行动→结果→悬念",
            },
            "character_motives": {
                "type": "array",
                "items": {"type": "string"},
                "description": "角色想做什么、为什么、原文证据",
            },
            "shot_beats": {
                "type": "array",
                "items": {"type": "string"},
                "description": "镜头节拍、信息目的和原文依据",
            },
            # v6.130（用户 2026-09-25 第二步）：计划是**本集内容取舍与预算的权威**
            # （小说原文仍是事实与台词的依据）。下面两个字段是"生成前可行性"的输入：
            # 选用的逐字台词（代码据此估时）与可省略内容（重选时的候选池）。
            "dialogue_lines": {
                "type": "array",
                "items": {"type": "string"},
                "description": "本集选用的逐字台词/独白，从原文逐字摘出（不改写、不自造）",
            },
            "narration_lines": {
                "type": "array",
                "description": "本集**图外旁白**（逐条编号 N1..Nn）：原文叙述里必须讲给"
                               "观众听、又拍不出来的内容。每条是**原文叙述的完整句子**，"
                               "不得改写、不得自造、不得伪装成人物台词；没有就给空数组",
                "items": {
                    "type": "object",
                    "properties": {
                        "text": {
                            "type": "string",
                            "description": "旁白正文（原文叙述原句，逐字）",
                        },
                        "source": {
                            "type": "string",
                            "description": "出处：这句旁白来自原文哪一句（同一句原文）",
                        },
                        "fact_refs": {
                            "type": "array",
                            "items": {"type": "integer"},
                            "description": "这条旁白讲出了哪几条必保留事实（F 序号）；"
                                           "没有就填空数组",
                        },
                    },
                    "required": ["text", "source", "fact_refs"],
                    "additionalProperties": False,
                },
            },
            "omittable": {
                "type": "array",
                "items": {"type": "string"},
                "description": "本集可省略的原文内容（不拍也不影响主线，重选时的候选池）",
            },
            "time_budget": {
                "type": "string",
                "description": "对白、动作、反应的大致分配倾向（不必报精确秒数，时长由代码估算）",
            },
        },
        "required": ["main_events", "characters", "emotional_arc", "climax", "end_hook",
                     "hook_spoken", "hook_carrier", "key_scenes",
                     "required_facts", "causal_chain", "character_motives", "shot_beats",
                     "dialogue_lines", "narration_lines", "omittable", "time_budget"],
        "additionalProperties": False,
    },
}



# ===========================================================================
# v6.77（第四阶段）：修复轮改为「完整镜头事务」
#
# 旧契约 `REPAIR_PATCH_SCHEMA` 返回字段级 `patches[]`。问题是：LLM 只补它想到
# 的字段，结构字段之间可以互不一致（补了 motion 没补 keyframes、补了 lf 没补
# frame_layouts.kfs），系统还得再跑 post_fix / hard_fix / timecode 去"兜"，
# 而接受判定比较的是「补丁 + 全部后处理副作用」——后处理引入的新阻断会把
# 本该通过的局部修复整轮拖回滚。
#
# 新契约要求返回**完整镜头对象**（与首次生成同构，复用 `_SHOT`），
# 使「结构字段成套出现」成为 schema 层保证，而不是事后校验。
# ===========================================================================
# v6.89（发现 14 选项 2，2026-09-22）：**单镜定向拆分**的响应契约。
#
# 背景：单镜内容需求 > cap（实测 9.8 / 12.5 / 14.7 / 20.2s）是唯一没被任何修复
# 路径消掉的桶，而 prompt 侧的「单条台词也可以切开」显式许可**已被证伪**——三个
# 候选行为逐字不变。故改为对**单个**被点名的超载镜头做一次定向拆分请求。
#
# 关键：`items` 直接复用 `_SHOT`（**24 个必填字段**）——返回的子镜在 schema 层
# 就不可能是空壳。这正是当年禁止「复制字段拆镜」要防的东西，而模型重生成的
# 子镜天然不踩（子镜的视觉字段是模型新写的，不是从父镜复制的）。
# plan_refs 是**管线维护的契约状态**（v6.138）：只在首次生成 schema 强制必填；
# 拆分/修复返回的镜头对象里**可选**——拆分子镜由管线按父镜注入（_scoped_split_one），
# 修复替换由 merge_authorized 按 target 保留，模型不声明也不算违约。
_SHOT_OPTIONAL_REFS = {
    **_SHOT,
    "required": [f for f in _SHOT["required"] if f != "plan_refs"],
}

SPLIT_SHOT_SCHEMA = {
    "name": "split_over_cap_shot",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {
            "sub_shots": {
                "type": "array",
                "minItems": 2,
                # v6.89 续：上限 3 → 4。提示词要求「最少段数 = ⌈需求 ÷ 上限⌉」，
                # 若某镜需求 > 3×上限（>24s），3 段就**不可能**满足——上限必须
                # 容得下那条指令，否则又是一处「判据永远不可能通过」。
                "maxItems": 4,
                "description": (
                    "把被点名的那**一个**超载镜头拆成的 2-4 个**完整**子镜。"
                    "每个子镜必须是与首次生成同构的完整镜头对象（24 个字段成套出现），"
                    "禁止只给变化字段、禁止留空壳。台词按原文**连续切分**、逐字不增不减。"
                ),
                "items": _SHOT_OPTIONAL_REFS,
            },
        },
        "required": ["sub_shots"],
        "additionalProperties": False,
    },
}


REPAIR_SHOT_REPLACEMENT_SCHEMA = {
    "name": "repair_shot_replacements",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {
            "shot_replacements": {
                "type": "array",
                "description": (
                    "只放**被点名镜头**的完整替换版本。未点名的镜头不要出现在这里。"
                    "每个 shot 必须是结构完整的镜头对象（与首次生成同构："
                    "narration/subtitle/prompt/motion_desc/ff_desc/lf_desc/"
                    "keyframes/frame_layouts/duration 等成套出现），"
                    "禁止只给发生变化的字段。"
                ),
                "items": {
                    "type": "object",
                    "properties": {
                        "shot_id": {
                            "type": "string",
                            "description": "目标普通镜头 index（如 \"4\"）",
                        },
                        "shot": _SHOT_OPTIONAL_REFS,
                    },
                    "required": ["shot_id", "shot"],
                    "additionalProperties": False,
                },
            },
            # v6.80（发现 9 #1）：hook 与普通镜头**字段要求不同**，必须分开承载。
            # 旧契约让 hook 也走 `_SHOT`，而真实 hook 用 `_HOOK`（多 mask_area、
            # 少 scene/location 等），模型只能产出不合规对象或被迫填假字段。
            "hook_replacement": {
                "type": "object",
                "description": "hook 的完整替换版本（只在 hook 被点名时输出）",
                "properties": {
                    "shot_id": {
                        "type": "string",
                        "description": "固定为 \"hook\"",
                    },
                    "shot": _HOOK,
                },
                "required": ["shot_id", "shot"],
                "additionalProperties": False,
            },
        },
        "required": ["shot_replacements"],
        "additionalProperties": False,
    },
}

# 补丁值可以是任意 JSON 子树，无法用固定 Shot 的 strict schema 表达。
# 本请求声明可选形态；本地字段授权、路径、单镜结构检查是最终准入边界。
_REPAIR_UPDATES = {"anyOf": [
    {"type": "object", "minProperties": 1, "additionalProperties": {}},
    {"type": "array", "minItems": 1, "items": {
        "type": "object", "properties": {"field_path": {"type": "string", "minLength": 1},
                                            "value": {}},
        "required": ["field_path", "value"], "additionalProperties": False}},
]}
for _replacement_key in ("shot_replacements", "hook_replacement"):
    _container = REPAIR_SHOT_REPLACEMENT_SCHEMA["schema"]["properties"][_replacement_key]
    _original = _container["items"] if _replacement_key == "shot_replacements" else dict(_container)
    _branches = [_original, {
        "type": "object", "properties": {"shot_id": {"type": "string"}, "updates": _REPAIR_UPDATES},
        "required": ["shot_id", "updates"], "additionalProperties": False}]
    if _replacement_key == "shot_replacements":
        _kf_additions = {
            "type": "array", "minItems": 1, "items": {
                "type": "object", "properties": {"frame": {"type": "object"},
                                                 "layout": {"type": "array", "items": {"type": "object"}}},
                "required": ["frame", "layout"], "additionalProperties": False}}
        _branches.append({"type": "object", "properties": {
            "shot_id": {"type": "string"}, "keyframe_additions": _kf_additions},
            "required": ["shot_id", "keyframe_additions"], "additionalProperties": False})
        # 2026-11-06：字段补丁与成对补帧**可以并用**——缺一段动作帧的同时还可能
        # 要补一处布局字段，只允许二选一会让另一半永远修不掉。
        _branches.append({"type": "object", "properties": {
            "shot_id": {"type": "string"}, "updates": _REPAIR_UPDATES,
            "keyframe_additions": _kf_additions},
            "required": ["shot_id", "updates", "keyframe_additions"],
            "additionalProperties": False})
        _container["items"] = {"oneOf": _branches}
        _container["description"] = ("仅点名目标；优先 updates 窄补丁，兼容完整 shot 与 "
                                     "keyframe_additions；updates 可与 keyframe_additions "
                                     "并用，完整 shot 必须单独使用。")
    else:
        REPAIR_SHOT_REPLACEMENT_SCHEMA["schema"]["properties"][_replacement_key] = {"oneOf": _branches}
REPAIR_SHOT_REPLACEMENT_SCHEMA["strict"] = False

# Only WP8 requests with an independently witnessed identity blocker opt in.
# Keep the ordinary/local recovery schema byte-for-byte unchanged.
REPAIR_SHOT_PROP_ADDITION_SCHEMA = {
    **REPAIR_SHOT_REPLACEMENT_SCHEMA,
    "schema": {
        **REPAIR_SHOT_REPLACEMENT_SCHEMA["schema"],
        "properties": {
            **REPAIR_SHOT_REPLACEMENT_SCHEMA["schema"]["properties"],
            "prop_additions": {"type": "array", "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "pattern": "^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$"},
                    "name": {"type": "string", "minLength": 1},
                    "aliases": {"type": "array", "items": {"type": "string", "minLength": 1}},
                },
                "required": ["id", "name"],
                "additionalProperties": False,
            }},
        },
    },
}


# Same shot envelope; only a server-authorized prop target may choose this branch.
_REPAIR_PROP_SPLIT_FIELDS = REPAIR_SHOT_PROP_ADDITION_SCHEMA["schema"]["properties"]
_REPAIR_SPLIT_REPLACEMENTS = _REPAIR_PROP_SPLIT_FIELDS["shot_replacements"]
REPAIR_SHOT_PROP_SPLIT_SCHEMA = {
    **REPAIR_SHOT_PROP_ADDITION_SCHEMA,
    "schema": {
        **REPAIR_SHOT_PROP_ADDITION_SCHEMA["schema"],
        "properties": {
            **_REPAIR_PROP_SPLIT_FIELDS,
            "shot_replacements": {
                **_REPAIR_SPLIT_REPLACEMENTS,
                "description": "Each target must use its authorized format in the request.",
                "items": {"oneOf": [
                    *_REPAIR_SPLIT_REPLACEMENTS["items"]["oneOf"],
                    {"type": "object", "properties": {
                        "shot_id": {"type": "string"},
                        "prop_split": {
                            "type": "object", "properties": {
                                "old_id": {"type": "string", "minLength": 1},
                                "frames": {"type": "array", "minItems": 1, "uniqueItems": True,
                                           "items": {"type": "string", "pattern": "^(ff|lf|kf[0-9]+)$"}},
                                "new_prop": _REPAIR_PROP_SPLIT_FIELDS["prop_additions"]["items"],
                            },
                            "required": ["old_id", "frames", "new_prop"], "additionalProperties": False,
                        },
                    }, "required": ["shot_id", "prop_split"], "additionalProperties": False},
                ]},
            },
        },
    },
}


REPAIR_PATCH_SCHEMA = {
    "name": "repair_patches",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {
            "patches": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "shot_id": {"type": "string"},
                        "field_path": {"type": "string"},
                        "value": {"type": "string"},
                    },
                    "required": ["shot_id", "field_path", "value"],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["patches"],
        "additionalProperties": False,
    },
}


# ========================================================================
# 规划重选的**操作** schema（v6.143，2026-09-26 用户决定）
# ========================================================================
# 为什么不再要整份计划：实测两次重选，模型把上一版计划**原样回显**（8 条节拍、
# 5 条事实逐字未动），而 `_plan_core_preserved` 把「没改动」判成合规 → 一次
# **毫无进展**的重选被记成成功。要求模型重写整份 JSON 既给了它「什么都不改」的
# 退路，也让验收只能靠事后比对。改成**只回操作**、由代码在旧计划上应用：
# 改了什么由操作决定，「什么都没改」变成显式的空操作，判据由代码给出。
REPLAN_OPS_SCHEMA = {
    "name": "replan_ops",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {
            "dialogue_ops": {
                "type": "array",
                "description": "台词替换操作；没有要换的就给空数组（**本键必填**："
                               "不要给 null）",
                "items": {
                    "type": "object",
                    "properties": {
                        "index": {
                            "type": "integer",
                            "description": "第几句（1-based，只填数字如 1，不要带 D 前缀）",
                        },
                        "replace_with": {
                            "type": "string",
                            "description": "换成哪个**逐字原文**片段（有列出替代的，必须取自反馈列出的候选）",
                        },
                    },
                    "required": ["index", "replace_with"],
                    "additionalProperties": False,
                },
            },
            # 2026-09-30 复核（请求与消费契约矛盾）：消费端 `apply_replan_ops` 要求
            # `fact_carriers`（动了台词/节拍就必须逐项声明承载），而本 schema 只允许
            # `dialogue_ops`/`beat_ops` 且 `additionalProperties: False` —— 严格 schema
            # 通道下**无法同时满足两边**。这里把消费端要读的字段一并声明（给空数组/空串）。
            "fact_carriers": {
                "type": "array",
                "description": "必保留事实的承载声明：{index, beat, mode}。**改台词/节拍时"
                               "逐项给全**（编号会顺延）；只改声明时可以只给要改的那几条。"
                               "**空数组 = 本批不改承载**（本键必填，缺省值就是「不改」）",
                "items": {
                    "type": "object",
                    "properties": {
                        "index": {
                            "type": "integer",
                            "description": "第几条必保留事实（1-based，只填数字如 1，不要带 F 前缀）",
                        },
                        "beat": {
                            "type": "integer",
                            "description": "承载它的节拍编号（用**改之后**的编号，只填数字如 2）",
                        },
                        "mode": {
                            "type": "string",
                            "description": "表达方式：画面、台词k（k 为台词编号）或 "
                                           "旁白k（k 为旁白编号）；必须与节拍自带的载体标注一致",
                        },
                    },
                    "required": ["index", "beat", "mode"],
                    "additionalProperties": False,
                },
            },
            "hook_carrier": {
                "type": "string",
                "description": "钩子那句的承载声明，形如 B3/台词2（钩子要求多句时用「；」分隔）。"
                               "**本批不涉及钩子承载就省略这个键**（省略 = 不改，旧声明原样保留）；"
                               "**只有确实要取消旧声明时才显式给空字符串**（空串 = 清除这个声明，"
                               "不是「不改」）",
            },
            "hook_spoken": {
                "type": "array",
                "items": {"type": "string"},
                "description": "钩子**必须说出口**的台词（逐字原文，必须是 dialogue_lines 的"
                               "子集）。**省略该键 = 不改**；**显式给空数组 = 清除这个声明**"
                               "（不再要求钩子说出口时用空数组，旧声明不会因为「空」被忽略）",
            },
            "narration_lines": {
                "type": "array",
                "description": "本集图外旁白的**完整**声明（逐条给 text/source/fact_refs）。"
                               "旁白编号 N1..Nn 会被 `旁白k` 引用，所以要改就**整表给全**；"
                               "**省略该键 = 不改**；**显式给空数组 = 清空本集旁白表**",
                "items": {
                    "type": "object",
                    "properties": {
                        "text": {"type": "string",
                                 "description": "旁白正文（原文叙述原句，逐字）"},
                        "source": {"type": "string", "description": "出处原文句"},
                        "fact_refs": {"type": "array", "items": {"type": "integer"},
                                      "description": "这条旁白承载的必保留事实序号"},
                    },
                    "required": ["text", "source", "fact_refs"],
                    "additionalProperties": False,
                },
            },
            "beat_ops": {
                "type": "array",
                "description": "节拍操作；没有要改的就给空数组（**本键必填**："
                               "不要给 null）",
                "items": {
                    "type": "object",
                    "properties": {
                        "op": {
                            "type": "string",
                            "enum": ["replace", "insert_after", "split"],
                            "description": "replace=改写该节拍；insert_after=在该节拍之后插入一条新节拍（index 给 0 = 插到最前）；split=把该节拍原地拆成 parts 里的多条",
                        },
                        "index": {
                            "type": "integer",
                            "description": "第几个节拍（1-based，只填数字如 2，不要带 B 前缀；指**改之前**的编号；insert_after 可用 0）",
                        },
                        "new_text": {
                            "type": "string",
                            "description": "该节拍的新正文：写 `节拍：<正文>｜…` 或**只给正文**都行（落计划时统一成 `节拍：…`）；**不含**｜载体：段，必须自带 ｜原文依据：“…”；op=split 时给空字符串",
                        },
                        "new_carrier": {
                            "type": "string",
                            "description": "载体标注：画面、台词k（k 为台词编号）或 "
                                           "旁白k（k 为旁白编号；旁白条目要在 `fact_refs` 里"
                                           "登记同一个事实序号）；沿用原载体就给**空字符串** "
                                           "（`\"\"`，不要给 null）；"
                                           "op=split 时给空字符串",
                        },
                        "parts": {
                            "type": "array",
                            "description": "仅 op=split 用：拆出来的各段（至少两段）；其他操作给空数组",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "new_text": {
                                        "type": "string",
                                        "description": "该段正文：写 `节拍：<正文>｜…` 或**只给正文**都行（落计划时统一成 `节拍：…`）；**不含**｜载体：段，必须自带 ｜原文依据：“…”",
                                    },
                                    "new_carrier": {
                                        "type": "string",
                                        "description": "该段载体：画面、台词k 或 旁白k",
                                    },
                                },
                                "required": ["new_text", "new_carrier"],
                                "additionalProperties": False,
                            },
                        },
                    },
                    "required": ["op", "index", "new_text", "new_carrier", "parts"],
                    "additionalProperties": False,
                },
            },
        },
        # 2026-10-02 复核 P1（**必填键的缺省填充值必须安全**）：`hook_carrier` **不能**
        # 必填——空串在消费侧是「清除」，模型"没有关于钩子的话可说"时按 schema 填的 `""`
        # 会静默清掉合法声明（离线回放：零问题计划 → 新增 `carrier_hook_unlabeled`）。
        # 该键仍在下文 `properties` 里声明（消费端要读），只是允许**省略**（= 不改）。
        # 同类键（`hook_spoken` / `narration_lines`）同理保持可省略。
        "required": ["dialogue_ops", "beat_ops", "fact_carriers"],
        "additionalProperties": False,
    },
}

# ---------------------------------------------------------------------------
# `screen_hybrid` 模式的首版 schema（主专题 §2/§3.1）
# ---------------------------------------------------------------------------
def _build_screen_hybrid_outline_schema() -> dict:
    """旧 schema + `screen_cards`（新模式用**文字卡**替代图外旁白）.

    刻意**另立一份**：旧模式的首版提示面与 schema 逐字不变，换模式不会动到旧稿的缓存身份。
    `narration_lines` 保留在 `required` 里——新模式要求模型**显式给空数组**，而不是靠
    "没写"表示没有旁白（与 `hook_spoken` 同一条口径：缺字段 ≠ 没有要求）。
    """
    import copy
    s = copy.deepcopy(OUTLINE_SCHEMA)
    s["name"] = "chapter_outline_screen_hybrid"
    s["schema"]["properties"]["screen_cards"] = {
        "type": "array",
        "description": "本集**画面文字卡**（逐条编号 C1..Cn）：姓名/字/年龄/身份/时间/地点/"
                       "背景等**镜头演不出来**的信息，用文字卡写清楚。每条卡挂在承载它的"
                       "那条节拍上，`text` 必须是**原文里逐字照抄的片段**（不许改写、"
                       "概括或自造）。新模式**不使用图外旁白**，`narration_lines` 给空数组。",
        "items": {
            "type": "object",
            "properties": {
                "beat": {"type": "integer",
                         "description": "承载这张卡的节拍序号（B 编号，1 起）"},
                "template": {"type": "string",
                             "enum": ["character", "time_place", "background"],
                             "description": "character=人物介绍；time_place=时空说明；"
                                            "background=背景信息"},
                "text": {"type": "string",
                         "description": "卡片正文：原文里**逐字**的一句或一段（可在原文"
                                        "一字不差地找到）"},
                "placement": {"type": "string",
                              "enum": ["info_panel", "info_panel_lower"],
                              "description": "卡位（同镜并显时两张卡必须占不同卡位）；"
                                             "不确定就给 info_panel"},
            },
            "required": ["beat", "template", "text"],
            "additionalProperties": False,
        },
    }
    s["schema"]["properties"]["beat_events"] = {
        "type": "array",
        "description": "**逐节拍的事件归属**：与 `shot_beats` **等长**，第 i 项是第 i 条节拍"
                       "承接的 `main_events` 序号数组（1 起）。每个主要事件至少要被一条节拍"
                       "承接，且事件在节拍里出现的先后**不得回退**。缺归属就留空数组，"
                       "不要按顺序猜。",
        "items": {"type": "array", "items": {"type": "integer"}},
    }
    s["schema"]["required"] = list(s["schema"]["required"]) + ["screen_cards", "beat_events"]
    return s


SCREEN_HYBRID_OUTLINE_SCHEMA = _build_screen_hybrid_outline_schema()


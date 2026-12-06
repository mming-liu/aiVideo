---
name: staging-blueprint
description: "v6.35 多人站位蓝图吸收（抖音 AIGC视觉笔记「导演站位台」→ 结构化 frame_layouts 字段 + 规则51 + validation 检查；char_layout 已退场为派生视图）"
license: MIT
user-invocable: false
tags: [aiVideo, prompt, storyboard, layout]
metadata:
  version: "2.0"
  updated: "2026-12-07"
  sources:
    - "抖音 @AIGC视觉笔记「站位功能/导演站位台」（自定义人物布局/机位视角/色块图导出）"
---

# 多人站位蓝图吸收（v6.35，站位台 → 结构化 `frame_layouts`）

> 外部技能吸收遵循惯例：规则进 `prompts.py`、schema 进 `deepseek_schema.py`、
> 检查进 `validation.py`、运行时进 `prompt_builder.py` / `vimax_bridge.py`。
> 本文件记录源→落地映射，供未来改动追溯。
>
> 吸收取舍：**不接 GUI 拖拽/色块图导出**（与全自动文字→视频流水线不兼容，逐镜人工
> 摆位不可行）；只吸收其核心思想——把抽象空间关系变成**确定性站位蓝图**，以
> 结构化 `frame_layouts` 承载，治「站位混乱 / 比例失衡」两个已知痛点。
>
> **2026-12-05（Wave 1）字段迁移**：`char_layout` 不再是事实源——生成端不写、
> 消费端不读它做决策；站位事实只写 `frame_layouts`（`prompts/main.md:71`）。
> `char_layout` 仅由代码按 `frame_layouts.ff` **单向派生**，作为旧下游的只读兼容
> 视图（`shared/frame_spec.derive_char_layout`）；遗留检查（如 `char_layout_surface`）
> 仍可在该派生视图上运行，但不得反向写回 `frame_layouts`。

## 源→落地映射

| # | 吸收点 | 来源（站位台） | 落地 |
|---|--------|----------------|------|
| 1 | 多人物位置关系确定性控制 | 站位台可拖拽摆位 | `shot.frame_layouts`（`ff` / `lf` / `kfs`）条目：`name` / `on_screen` / `position` / `pose` / `gaze_target` / `props`（+ `support` / `states`） |
| 2 | 大场面/多人布局模板 | 站位台预设布局 | 规则51「多人站位蓝图」：对峙型/群像型/比例层级锚定，见 `prompts.py` SYSTEM_PROMPT 末 |
| 3 | 参数化精准控制 | 站位台参数面板 | `step02_video_gen/prompt_builder._build_character_layout_block` **优先读 `frame_layouts.ff`**（`shared.frame_spec.get_frame_spec`）；仅当整镜没有 `frame_layouts` 时才回退旧字段 `char_layout` |
| 4 | 站位落地到帧 | 站位台机位画面 | `shared/frame_spec`（`inspect_frame_spec` / `get_frame_spec`）+ `shared/prompt_facts.project_frame_facts`（按 `on_screen` 投影在场实体） |
| 5 | 布局合规校验 | 站位台导出可核对 | `validation._check_multi_person_staging`（缺布局/编造角色/同侧拥挤，warning-only）；`frame_layouts` 内部一致性由 `_check_frame_layouts` 一族负责 |

## 三张站位蓝图（规则51 正文）

1. **对峙型（双人对立/过肩/正反打）**：A 固定画左、B 固定画右（或反之），隔物对坐/对站、朝向相对；威胁源在其目标方向一侧（配合规则41 视线耦合，多人视线汇成闭合三角）。
2. **群像型（3人及以上同框）**：主位居画中靠前，其余按画左/画右/画中扇形展开，禁止全挤同侧；前中后景拉开纵深（前景半身、中景全身、后景剪影）。
3. **比例/层级锚定（治比例失衡）**：前景主体画大、后景陪体画小，相对尺寸符合规则25 物体容量（船上几人就几人、不超额）；禁止「两人近景同大」的透视扁平。

## frame_layouts 字段契约（唯一事实源）

```json
"frame_layouts": {
  "ff": [
    {"name": "角色甲", "on_screen": true, "position": "画左", "pose": "站立",
     "gaze_target": "角色乙", "props": [], "support": {"id": "boat_1", "kind": "一叶小舟", "surface": "船头甲板"}, "states": ["站立"]}
  ],
  "lf": [],
  "kfs": [[ /* 与 keyframes[0] 等长的出镜表 */ ]]
}
```

- `name` 须与顶层 `characters.identifier` 一致（校验 #2 拦截编造路人）
- `on_screen`：**在画内 = `true`；已离场/画外 = `false`**。已离场角色**保留条目并置 `false`**，不得删除（删除会触发 `static_subject_frame_gap` 尾帧蒸发并整轮回滚）；**不得**把 `on_screen=false` 的条目当作「仍在画内」计数
- `position` 值域：画左/画右/画中/前景/中景/后景（可组合本场景空间锚点，如船头/船尾）；**不要写叙事状态**（画外/屋内/水下）——会被判缺空间词
- `gaze_target` 值域：角色名 / 画左 / 画右 / 画上 / 画下 / 无
- `props`：该帧时刻**实际持有/佩戴**的道具（不是角色标配）；散文写「已脱手/滑落/放下」时不得保留
- `pose`：≤15 字自由态词；`support` / `states`：承载面与伤情/静止状态（生图与 QC 消费）
- `kfs[i]` 与 `keyframes[i]` **等长且按序号对应**；空镜三桶均为 `[]`
- 本镜全程不出现的角色不写进任何帧；起始帧尚未入画、本镜内会出场的角色，`ff` 写它**首次入画的位置**

## 校验边界

- `frame_layouts` 为 per-frame 事实源：`kfs` 非空时必须与 `keyframes` 一一对齐；缺失/非法会触发对应 blocking 或确定性自愈
- 新 check **warning-only**（沿用 v6.24/v6.25 惯例）
- 触发门控：多人同框（文本探测 ≥2 角色）才查缺布局，空镜/单角色不触发，防误报刷屏
- 消费端口径：**结构化优先 + 文本扫描兜底**；旧脚本无 `frame_layouts` 时回退 `char_layout`，行为与迁移前一致
- 旧 `char_layout` 契约（`name/position/facing/role/surface`）仅保留兼容读取，不再作为 schema 必填或生成目标

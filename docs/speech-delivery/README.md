# 发声语义、动作冲突与口型同步治理（工作包 S01–S09）

> 本目录是**唯一**工作包与证据索引，不按每次运行新建顶层文档。
> 计划来源：用户 2026-12-03 交付的《发声语义、动作冲突与口型同步治理完整实施计划》。
> 实施分支：`feat/qc-v2-architecture`（工作树继续沿用，不重置、不 stash 并行修改）。

## 一、目标

| 缺陷 | 本包的位置 |
|---|---|
| 同一角色在占嘴动作（饮酒/进食/吹奏）未结束时被安排实际开口 | S02 契约 + S03 生成前阻断 |
| 剧本允许说话，但视频请求没有安排说话人、开口区间与听者表现 | S03 生成 + S04 请求 |
| 视频里的嘴部运动与最终播放的人声不一致 | S05 真实回验 + S08/S09 条件口型 |

**不承诺**固定改善比例、不按镜头占比预估收益、不切换默认视频/TTS 模型、混响默认关闭。
Lip-Sync 只做有限样本实验；未实测、未核验身份的结果不得标成"同步通过"。

## 二、单一发声契约 `speech_execution.v1`

实现：`shared/speech_execution.py`（纯接口，无 I/O、无模型调用）。

### 2.1 字段与位置

| 字段 | 权威位置 | 取值 | 语义 |
|---|---|---|---|
| `voice_delivery` | 计划 `speech.voices[Dn|Nn].voice_delivery`；编辑视图 `dialogue_units[]/narration_units[].voice_delivery` | `spoken` / `inner_monologue` / `narration` | 这条声音在故事世界里怎么被听见 |
| `speech_windows` | 脚本 `shots[i].speech.windows[]` | 见下 | 本镜的开口区间与可见性 |
| `mouth_blocks` | 脚本 `shots[i].speech.mouth_blocks[]` | `actor` / `start_sec` / `end_sec` / `reason` | 角色不能实际说话的区间 |

窗口字段：`voice_ref`（`Dn`/`Nn`）、`text_span`（**声音文本内** code point 半开区间）、
`start_sec`/`end_sec`（**镜头局部**秒，半开）、`speaker_visibility`
（`on_screen`/`off_screen`/`unknown`）、`mouth_visibility`
（`visible`/`obscured`/`out_of_frame`/`unknown`）、`sync_requirement`
（`none`/`performance`/`precise`）。

**为什么这样分**：`voice_delivery` 是声音**实体**属性（一句话跨两镜不会变成心声）；窗口与
占嘴区间是**镜头局部**事实（6 秒镜头的第 3–6 秒）。二者由
`resolve_speech_execution(script, plan=…)` 合并成下游唯一消费形态。

### 2.2 关键判据（`check_speech_execution` / `planned_fit_problems`）

| 判据 | 级别 | 判据来源 |
|---|---|---|
| 字段缺失 / `null` / 空白 / 未知枚举 / 越界 / 反向区间 | reject | 结构确定 |
| 同一镜两条声音时间窗重叠 | reject | 时间线按顺序播放，重叠不可同时满足 |
| `spoken` 的说话人占嘴区间与实际开口区间重叠 | **reject（与是否出镜无关）** | 物理冲突；反打/遮挡不豁免 |
| 声音文本 `text_span` 不重不漏 | reject | 漏配/重复播放 |
| `inner_monologue`/`narration` 的 `sync_requirement != none` | reject | 语义矛盾 |
| 说话人在画、嘴可见却标 `sync_requirement=none` | advisory | 规划风险 |
| 估时装不进窗口 | advisory（"规划不足"） | 代码估时，**不是真实音频结论** |
| 身份未核验的实测时长 | reject（不判通过） | 只有 verified+sha256 才算实测 |
| 实测超出可用窗口 | reject | 真实音频 |

旧稿（计划无 `speech` 块）⇒ 状态 `legacy_unclassified`：保持旧消费，**不推断**为心声、
不宣称同步通过、不产生阻断项。声明契约后缺字段 ⇒ `invalid`，不降级。

### 2.3 纯接口

```python
resolve_speech_execution(script, *, plan=None) -> dict   # status/voices/shots/problems
check_speech_execution(execution, *, durations, measured_units=None) -> list[dict]
planned_fit_problems(execution, *, durations, estimator=None) -> list[dict]
gate_problems(script, *, plan=None, include_planned=True) -> (execution, problems)
render_windows(execution, shot_index) -> list[str]
```

投影：`plan_deliveries` / `write_plan_deliveries` / `remap_plan_deliveries` /
`view_deliveries` / `view_voice_order` / `apply_view_deliveries`。

## 三、消费接线（各模块）

| 模块 | 入口 | 要求 |
|---|---|---|
| S03 | `_text_gen/deepseek_schema.py`、`step01_script_gen/prompts.py`、`step01_script_gen/main.py`（终稿门） | 计划生成声明 `voice_delivery`；脚本出声镜必须带 `speech.windows`；占嘴冲突在落盘/提交前阻断 |
| S04 | `step02_video_gen/prompt_builder.py`、`shared/i2v_motion_prompt.py`、`step02a_frame_gen/execution_plan.py`、Step02b `--plan-only` | 最终请求保留说话人与先后顺序；心声/旁白不追加画内开口；首尾帧与发声时刻一致；请求身份含发声摘要 |
| S05 | `step03_tts_audio/parts/units.py`、`shared/voice_preparation.py`、`step04_merge/{audio_fit,timeline,parts/timeline}.py`、`shared/subtitle_contract.py` | `SpeechUnit` 携带语义与窗口；真实时长回验；播放位置/速度与口型输入一致；超窗返回生产者 |
| S06 | `step04_merge/timeline.py::TimelineAudioTrack`、`backends/ffmpeg.py::compile_graph` | 逐轨可选 `inner_monologue_light`；干声保留；只作用于明确的心声轨 |
| S08/S09 | 实验与条件接入 | 无权重/设备/收益 ⇒ `not_run` / 不接入，不伪造效果 |

**精准口型顺序固定**：真实 TTS → 最终播放速度与区间 → 干声同步输入 → Lip-Sync → 合成。
后续改变语速/裁切/延迟/时间映射必须使口型候选失效。

## 四、验收与证据

- 必要矩阵见计划 §6.1；离线矩阵、受控样片与真实运行**分别记账**。
- 命令：`python -m pytest <受影响用例>`、`ruff check`、`python tools/ruff_gate.py`、
  `python tools/workspace_size_audit.py --check-hygiene`、`tests/tools/test_workspace_hygiene.py`。
- 保护清单（S01）与执行后摘要对比见 §五。

## 五、模块状态

| 模块 | 状态 | 证据 |
|---|---|---|
| S01 | 完成 | `S01-baseline.md`（代码/输入/配置/保护清单/受控样本） |
| S02 | 完成 | `shared/speech_execution.py`、`shared/presentation_contract.py` 投影与冻结、`tests/shared/test_speech_execution.py`（63 例） |
| S03 | 完成（真实模型仅 1 次轻量计划） | `_text_gen/deepseek_schema.py`、`step01_script_gen/{lightweight_plan,prompts,main}.py`、`shared/execution_semantics.py`、`shared/script_preflight.py`、`tests/step01_script_gen/test_speech_execution_gate.py`（20 例） |
| S04 | 完成（离线请求侧） | `shared/speech_request.py`、`step02_video_gen/{prompt_builder,parts/frozen,request_plan,submit_poll}.py`、`_video_gen/*`、`step02a_frame_gen/execution_plan.py`、`step02b_video_gen/main.py`、`tests/step02b_video_gen/test_speech_request.py`（17 例） |
| S05 | 完成（离线 + 既有实测音频） | `tts/{models,synthesis_job}.py`、`step03_tts_audio/parts/{units,speakers}.py`、`shared/voice_preparation.py`、`step04_merge/{audio_fit,timeline,parts/timeline,srt_gen,main}.py`、`shared/subtitle_contract.py`、`tests/step04_merge/test_speech_window_timeline.py`（21 例） |
| S06 | 完成（离线） | `step04_merge/timeline.py`、`step04_merge/backends/ffmpeg.py`、`tests/step04_merge/test_speech_effect.py`（11 例） |
| S07 | 完成（离线矩阵 + 现场候选 + 1 次真实轻量计划） | `S07-acceptance-matrix.md`、`evidence-index.md`、`evidence/`、`candidates/` |
| S08 | `not_run` | `S08-lipsync-not-run.md` |
| S09 | 不接入（依据 S08 `not_run`） | `S09-decision.md` |

> 状态只写**已核对证据**支持的结论；未跑项写 `not_run`/`not_measured`（见 `evidence-index.md` §8）。
> 正式采纳、覆盖与发布**未发生**，候选仅用于隔离评阅。

# S07 主线集成：必要矩阵与验收记录

本文件是计划 §6.1 的**执行矩阵**：场景 → 实际入口 → 关键断言 → 证据。
离线、受控媒体、现场回放、真实模型调用**分开记账**；`exit 0` 不作为唯一成功条件。

## A. 契约与投影（S02）

| # | 场景 | 实际入口 | 关键断言 | 证据 |
|---|---|---|---|---|
| A1 | 合法「先饮后说」 | `resolve_speech_execution` + `check_speech_execution` | `resolved`、无 reject、窗口 `[3,8)`、占嘴 `[0,2)` | `tests/shared/test_speech_execution.py::test_legal_sample_resolves_and_passes` |
| A2 | 同人同时间饮酒与对白 | 同上 | `speech_mouth_conflict`，含 `actor=甲`/`voice_ref=D1`/`overlap=[4,5)` | `::test_same_actor_drinking_while_speaking_is_rejected_with_location`；`::test_controlled_media_reject_control_points_at_actor_voice_and_interval` |
| A3 | 嘴被遮 / 标画外 | 同上 | 冲突**不**被豁免（反打不是免罪符） | `::test_conflict_is_not_exempted_by_mouth_visibility_or_offscreen` |
| A4 | 听者进食、他人说话 | 同上 | 不误拦、不换说话人 | `::test_other_person_drinking_does_not_block_the_speaker` |
| A5 | 心声 / 旁白 / 画外对白 | `resolve` + 语义词表 | 三者不混用；心声/旁白不要求口型；`sync_requirement` 必须是 `none` | `::test_inner_monologue_may_drink_and_speak`、`::test_narration_needs_no_mouth_motion`、`::test_non_spoken_delivery_cannot_require_lip_sync` |
| A6 | 缺失 / `null` / 空白 / 未知枚举 / 越界 / 反向区间 | 同上 | 逐项 reject 且带字段路径 | `::test_bad_delivery_values_are_rejected_with_path`、`::test_window_field_violations_are_rejected`、`::test_window_beyond_shot_duration_is_rejected` |
| A7 | 同一镜两条声音时间窗重叠 | 同上 | `speech_window_overlap` | `::test_two_windows_in_one_shot_may_not_overlap` |
| A8 | 声音文本漏配/重复 | 同上 | `speech_text_coverage_gap` / `_overlap` | `::test_text_coverage_gap_and_overlap_are_rejected` |
| A9 | 旧稿无契约 | 同上 | `legacy_unclassified`、无 reject、不伪造 | `::test_legacy_plan_is_unclassified_not_rejected`、`::test_legacy_plan_roundtrip_has_no_speech_block` |
| A10 | 编辑视图往返 | `view_from_plan` / `plan_from_view` | 语义随 uid 往返；编号重排后跟随实体 | `::test_view_carries_delivery_and_projection_rebuilds_it`、`::test_view_projection_follows_renumbering_not_text` |
| A11 | 修订尝试静默改语义 | `apply_editable_view` | `view_voice_delivery_changed` / `speech_delivery_missing` | `::test_revision_cannot_silently_change_delivery`、`::test_revision_cannot_add_voice_without_delivery` |
| A12 | 计划重排/收窄 | `apply_voice_order_projection`、`_remap_dialogue_refs`、`_remap_narration_refs` | 语义键随编号重映射，剔除项撤下 | `::test_voice_order_projection_remaps_delivery`、`::test_dialogue_narrowing_drops_and_remaps_delivery`、`::test_narration_narrowing_remaps_delivery` |
| A13 | 受控媒体实测通过 | 合成 4.6 s 音 + 身份边车 → `measured_speech_units` → `check` | 4.6 s 放进 `[3,8)` 通过；摘要不符不进实测 | `::test_controlled_media_identity_gate_and_measured_fit` |
| A14 | 实测超窗 / 未核验 | `check_speech_execution` | verified 才判 overflow；未核验只报 `speech_measure_unverified` | `::test_verified_measured_overflow_is_rejected`、`::test_unverified_measurement_cannot_prove_sync` |

## B. 现场回放（第 1 章第 5 镜，隔离候选，非正式稿）

| # | 场景 | 入口 | 结果 | 证据 |
|---|---|---|---|---|
| B1 | 正式稿当前状态 | `tools/voice_unit_report.py --plan-from-script`（零模型调用） | `legacy_unclassified`；4 条对白、0 发声窗口；不阻断 | `evidence/legacy_formal.speech.json` / `.md`；第 5 镜人声 4.24 s 实测身份见 `S01-baseline.md` §2 |
| B2 | 补上契约 + 保持现有动作（3–6 s 饮酒） | `--speech-only` + 候选 `candidates/shot5_as_generated.json` | `invalid` / `speech_mouth_conflict`：杨旭 `[3,6)` 饮酒 vs D1 开口 `[0,6)`，重叠 `[3,6)`；实测 4.24 s 身份核验通过 | `evidence/shot5_as_generated.speech.json` / `.md` |
| B3 | 合法修复（1.5 s 内先饮，1.5–6 s 低吟） | `--speech-only` + `candidates/shot5_repaired_timing.json` | `resolved`，无拒收；4.24 s 放进 4.5 s 窗口 | `evidence/shot5_repaired_timing.speech.json` / `.md` |

> B2/B3 是**派生候选**（只含第 4、5 镜与 D1），不是正式稿；不覆盖、不采纳。
> 正式稿未改：`script_result.json`/`step01_commit.json` 的 SHA-256 与 §S01 一致。

## C. 生成与请求（S03/S04）

| # | 场景 | 入口 | 断言 | 证据 |
|---|---|---|---|---|
| C1 | 新计划声明发声语义 | 轻量计划 schema/提示/`build_plan` | `voice_units[].voice_delivery` 必填；`inner_monologue` 有原文依据；缺省按 kind | `tests/step01_script_gen/test_speech_execution_gate.py`（20 例）；真实调用见 C6 |
| C2 | 出声镜头必须带窗口 | Step01 终稿门 | 缺窗口 ⇒ `speech_window_missing`，阻断提交 | 同上（`_speech_gate` 用例） |
| C3 | 占嘴冲突在生成前阻断 | Step01 终稿门 + Step02b `--plan-only` | `SpeechExecutionBlocked` / `blocked`，含代码与镜头 | S03 gate 用例；`tests/step02b_video_gen/test_speech_request.py`（17 例） |
| C4 | 最终提示保留发声要求 | `build_motion_prompt`/`prompt_builder` | 压缩后仍有说话人、区间、先后顺序；心声不追加张口 | B 的 provider 压缩用例：正文压到 ≤500 字符而块逐字保留 |
| C5 | 请求身份含发声摘要 | provider `prepare_request` | 语义/窗口变化 ⇒ 身份变化；旧稿不变 | `test_speech_request.py` 摘要身份用例 |
| C6 | **真实 Step01 轻量计划**（dsh、订阅端点） | `generate_lightweight_outline_result`（样本 `samples/real_step01_sample.txt`、`..._b.txt`） | 两次都产出 `voice_delivery` 并经 `build_plan` 写成 `plan["speech"]`（`D1/D2=spoken`、`N1=narration`），`plan_deliveries` 无问题 | `evidence/step01_real_outline.json`、`evidence/step01_real_outline_b.json`；实际 **2 次底层请求**（`c95244a020d3e40b6`、`c15e615a66b6a4daa`，均无重试，上限 3） |

> C6 的**边界**：两次整份计划都是 `executable=False`，原因是**既有**承载契约
> `carrier_fact_missing` / `carrier_unlabeled`（样本 B 另有 `carrier_fact_visual_mismatch`）——
> 与发声契约无关，也不是本包引入的回归（`lightweight_plan.py` 的 diff 未删除/改写任何既有
> 承载规则）。本次只证明"新字段能被真实模型产出并写成计划块"，**不**证明整份计划可执行、
> 也不证明脚本里会写满发声窗口；按计划"连续同类契约失效时停止同条件采样"停在第 2 次。

## D. 音频与时间线（S05/S06）

| # | 场景 | 入口 | 断言 | 证据 |
|---|---|---|---|---|
| D1 | `SpeechUnit` 携带语义与窗口 | `build_speech_units` | 新字段进入请求键；旧单元不变 | `tests/step04_merge/test_speech_window_timeline.py`、`tests/step03_tts_audio` 回归 |
| D2 | 真实时长回验 | `build_duration_audit`/`measure_units` | 只有实测+边车身份核验判 overflow；未实测 `not_measured` | `test_unverified_measurement_is_not_measured_not_overflow`、`test_measured_audio_overflows_three_second_window_with_fields` |
| D3 | 播放绑定窗口、变速只一次 | `audio_fit` + `_build_timeline` | 起点=窗口起点；渲染音频实际从窗口开始；`gentle_atempo` 不叠加 | `test_track_starts_at_speech_window_not_shot_start`、`test_rendered_speech_actually_starts_at_window`、`test_gentle_atempo_is_applied_once` |
| D4 | 字幕同源 | `subtitle_contract` / `srt_gen` | cue 起点与轨道起点一致，时间轴推进按镜头真实结束 | `test_subtitle_and_track_share_the_same_start` |
| D5 | 心声逐轨效果 | `TimelineAudioTrack` + `compile_graph` | 只作用心声音轨；干声保留；起点不漂移；无削波 | `tests/step04_merge/test_speech_effect.py`（11 例） |

## E. 门禁

| 检查 | 命令 | 结果 |
|---|---|---|
| ruff（本包文件） | `python -m ruff check <files>` | 通过（S02 阶段） |
| ruff 门禁 | `python tools/ruff_gate.py` | `F401: 188, F811: 12`，无新增 |
| 工作区卫生 | `python tools/workspace_size_audit.py --check-hygiene` | `ok: true` |
| 卫生测试 | `python -m pytest tests/tools/test_workspace_hygiene.py` | `16 passed` |
| 受影响全量 | 见 `evidence-index.md` §1–§4 | 分模块通过；合并统计以最终运行为准 |

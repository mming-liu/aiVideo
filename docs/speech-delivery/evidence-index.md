# 证据索引（持续更新）

本文件只登记**已执行**的命令、读数与产物路径。未执行项写 `not_run`，未实测写
`not_measured`；`exit 0` 不作为唯一成功条件。

## 0. 代码与输入身份

| 项 | 值 |
|---|---|
| 实施前 HEAD | `5e58992578047b74b32eaab329fa8918033a8ebf` |
| 分支 | `feat/qc-v2-architecture` |
| 并行脏文件（实施前） | `AGENTS.md`、`docs/spatial-contract/S07-audit.md`、`step02a_frame_gen/execution_plan.py`、`tests/step02a_frame_gen/test_m05_plan_consumption.py`（sha256 见 `S01-baseline.md`） |
| 输入/媒体/配置身份 | 见 `S01-baseline.md` §2–§3 |

## 1. S02 契约（`shared/speech_execution.py`）

| 命令 | 结果 |
|---|---|
| `python -m pytest tests/shared/test_speech_execution.py -q` | `63 passed` |
| `python -m pytest tests/shared tests/step01_script_gen -q`（消费侧回归，S02 阶段） | `5092 passed, 175 skipped, 1 xfailed`（435 s） |
| `python -m pytest tests/shared/test_presentation_contract.py tests/step01_script_gen/test_narration_voice_delivery.py tests/step01_script_gen/test_voice_reclass.py -q` | `131 passed` |
| `python -m ruff check shared/speech_execution.py tests/shared/test_speech_execution.py tools/voice_unit_report.py step01_script_gen/plan_feasibility.py shared/presentation_contract.py` | `All checks passed!` |

覆盖：合法/占嘴冲突/遮挡与画外不豁免/听者进食/心声与旁白/字段级拒收/窗口重叠/文本覆盖/
旧稿 `legacy_unclassified`/视图往返与重编号/修订冻结/计划重排与收窄/受控媒体实测身份门。

## 2. S03 Step01（schema / 提示 / 终稿门 / 语义检查 / 预检）

| 命令 | 结果 |
|---|---|
| `python -m pytest tests/step01_script_gen/test_speech_execution_gate.py tests/shared/test_speech_execution.py -q` | `83 passed` |
| `python -m pytest <S03 报告列出的 16 个受影响文件> -q` | `469 passed` |
| `python -m pytest tests/step01_script_gen/test_step01_commit.py::test_all_entry_points_route_through_one_commit_function -q` | `passed`（诊断落盘移到 `orchestrator/persist.py` 后） |
| `python tools/ruff_gate.py` | `current: {'F401': 188, 'F811': 12}`，无新增（既有 F401 见 §7） |

注：诊断写盘从 `main.py` 移到 `step01_script_gen/orchestrator/persist.py::dump_speech_blocked()`
——`main.py` 的 BEST-GUARD→main() 区间有既有静态守卫禁止落盘调用，`_speech_gate` 只调用
`_mps.dump_speech_blocked()`。

## 3. S04 Step02（请求块 / 帧要求 / 身份 / plan-only）

| 命令 | 结果 |
|---|---|
| `python -m pytest tests/step02b_video_gen/test_speech_request.py -q` | `17 passed` |
| `python -m pytest tests/step02_video_gen tests/step02a_frame_gen tests/step02b_video_gen -q` | `537 passed, 8 skipped`（既有 `output/` 现场夹具缺失） |
| `python -m pytest tests/_video_gen -q` | `7 passed` |
| `python -m pytest tests/integration/test_chain1_video_recovery.py tests/integration/test_chain6_candidate_admission.py -q` | `12 passed` |

行为证据：provider 压缩后正文 ≤500 字符而 `【发声执行】` 块逐字保留；plan-only 合法样本
`verdict=ready`、`provider_prompt_available=true`、`mismatches=[]`；占嘴冲突样本
`entry.code=speech_execution_blocked`、`generations=0`、`network_calls=0`。

## 4. S05/S06（音频回验 / 时间线 / 逐轨效果）

| 命令 | 结果 |
|---|---|
| `python -m pytest tests/step04_merge/test_speech_window_timeline.py -q` | `21 passed` |
| `python -m pytest tests/step04_merge/test_speech_effect.py -q` | `11 passed` |
| `python -m pytest tests/step04_merge/test_speech_binding_gate.py -q` | `11 passed`（复核 P1/P2 修复） |
| `python -m pytest tests/step04_merge tests/step03_tts_audio tests/shared/test_speech_execution.py -q` | `319 passed, 2 skipped`（既有正式章夹具缺失） |

行为证据：窗口起点≠0 时轨道/字幕/渲染音频都从窗口起点开始；4.24 s 实测进 6 s 窗口 `fit`、
进 3 s 窗口 `overflow`（带 `voice_ref`/`actual_sec`/`window_sec`/`overflow_sec`）；
未核验实测记 `not_measured`；`gentle_atempo` 只应用一次；`inner_monologue_light` 只作用于
`voice_delivery=inner_monologue` 轨（其它语义 `effect_delivery_mismatch` 拒收），干声文件
sha256 前后不变，干声/效果起点差 < 20 ms。

## 5. S07 现场回放（隔离候选，零模型调用）

| 命令 | 结果 |
|---|---|
| `python tools/voice_unit_report.py --chapter-dir <正式章> --plan-from-script --speech-only --out-json docs/speech-delivery/evidence/legacy_formal.speech.json` | `legacy_unclassified`，0 reject |
| 同上 + `--script docs/speech-delivery/candidates/shot5_as_generated.json --plan-json .../plan_shot5_scope.json` | `invalid` / `speech_mouth_conflict`（杨旭 `[3,6)` 饮酒 vs D1 `[0,6)` 开口） |
| 同上 + `--script .../shot5_repaired_timing.json` | `resolved`，0 reject（4.24 s 进 `[1.5,6)`） |

实测输入：`shot_5.mp3` 4.240 s、sha256 `d2149…`、边车 `script_revision=6cb60fa9…`、
`artifact_hash` 与文件摘要一致（`S01-baseline.md` §2）。

## 6. 真实 Step01 请求台账（dsh / 订阅端点）

| 项 | 值 |
|---|---|
| 通道核对 | `python tools/production_context.py --check-channel` → `provider=agent_plan`、`endpoint=https://opencode.ai/inference/go/openai/v1/chat/completions`、`subscription=true`、`model=deepseek-v4.1-flash`、`model_sends=0` |
| 样本 A | `samples/real_step01_sample.txt`（匿名，5 段，约 110 字） |
| 样本 B | `samples/real_step01_sample_b.txt`（匿名，9 段，约 330 字，3 名角色、6 句对白） |
| 实发 | **2 次**底层请求，每次回答均为 1 次、无重试：`c95244a020d3e40b6`（A）、`c15e615a66b6a4daa`（B） |
| 结果 · 发声契约 | 两次都产出合法 `speech` 块并经 `build_plan` 写成 `plan["speech"]`：A = `D1/D2=spoken`、`N1=narration`；B = `D1/D2=spoken`、`N1=narration`；`plan_deliveries` 无问题 |
| 结果 · 整份计划 | 两次都 `executable=False`：既有承载契约 `carrier_fact_missing` / `carrier_unlabeled`（B 另有 `carrier_fact_visual_mismatch`），与发声契约无关 |
| 产物 | `evidence/step01_real_outline.json`、`evidence/step01_real_outline_b.json` |

**为什么停止在第 2 次（计划止损口径）**：两次都是同一类契约失效（承载关系），按
"连续出现同类契约失效时停止同条件采样，回到请求、解析与模型策略分析"停止。静态分析
（`git diff step01_script_gen/lightweight_plan.py`）确认本轮**没有删除或改写**任何既有承载
规则，只新增了 `voice_delivery` 字段与说明；两次真实回答里 `voice_delivery` 都被正确产出，
所以**不存在"新字段挤掉了承载声明"的文本证据**。剩余 1 次请求额度未使用（上限 3）。

**边界**：这两次只证明"新字段能被真实模型产出并写成计划块"，**不**证明整份计划可执行、
也不证明脚本会写满 `speech.windows`；后者需要完整 Step01 生成（远超 3 次请求上限），
本轮不做。已记录的 `carrier_*` 失败属于既有计划契约，不是本包引入的回归，也未被本包修复。

## 7. 治理门禁与保护清单

| 检查 | 结果 |
|---|---|
| 受影响全量（单进程）：`python -m pytest tests/shared tests/step01_script_gen tests/step02_video_gen tests/step02a_frame_gen tests/step02b_video_gen tests/step03_tts_audio tests/step04_merge tests/tts tests/tools tests/_video_gen -q` | **`6357 passed, 187 skipped, 1 xfailed`**（654.85 s，exit 0）。skip 全部为既有外部数据集/正式章夹具缺失或平台限制（`jsonschema` 未安装、符号链接不允许等），无本包新增 skip |
| `python tools/ruff_gate.py` | 无新增（`F401: 188, F811: 12`）。既有基线差异：`shared/script_preflight.py` 的 `spatial_contract_verified` 未使用导入（HEAD 已存在，本次顺手删除，使门禁回到 0 差异） |
| `python tools/workspace_size_audit.py --check-hygiene` | `ok: true`（全部子项通过） |
| `python -m pytest tests/tools/test_workspace_hygiene.py -q` | `16 passed` |
| `git diff --check` | 无空白错误（exit 0） |

保护清单前后摘要（实施前 = 实施后，逐字节）：

| 对象 | SHA-256 |
|---|---|
| `script_result.json` | `0a1756a2…` ✔ |
| `step01_commit.json` | `8ecb35c7…` ✔ |
| `step01_adoption.json` | `97c8faa9…` ✔ |
| `clips/clip_4.mp4` | `bb81fc9e…` ✔ |
| `clips/clip_5.mp4` | `2ba82a28…` ✔ |
| `audio/shot_5.mp3` | `d214956c…` ✔ |
| `锦衣夜行_77119小说.txt` | `5cea5ad4…` ✔ |

## 7.1 复核修复（P1/P2，零模型调用）

| 项 | 结论 |
|---|---|
| **P1** 一镜多窗口/绑不唯一 | 旧行为：只 WARN，随后按 `speech_window=None` 从 `t=0` 整镜播放（人声会落回占嘴区间）。已改为 `tts_mix` 下抛 `RenderError(speech_window_binding_ambiguous, exit_code=2)`，带镜头号与原因；非 `tts_mix`（不放置对白 TTS 轨）只记录、不伪造窗口 |
| **P2** 心声无局部窗口 | 旧行为：`if speech_window:` 把整条绑定丢掉 ⇒ `voice_delivery` 变空、`MERGE_INNER_MONOLOGUE_EFFECT=1` 静默失效。已改为保留含 `voice_delivery` 的绑定；旁白轨新增 `_enrich_narration_speech` 透传语义与效果（普通旁白/关闭效果仍为 `none`） |
| 测试 | 新增 `tests/step04_merge/test_speech_binding_gate.py`（11 例），含「合法一镜多窗口 + 中间占嘴区间 ⇒ 阻断」与「仅语义绑定保留」 |
| 验证（干净 worktree `db0358d`） | `tests/step04_merge` + `tests/shared/test_speech_execution.py` = **226 passed / 2 skipped**（既有正式章夹具缺失）；`ruff_gate` 无新增 |

## 8. 未运行 / 未实测

| 项 | 状态 | 原因 |
|---|---|---|
| 真实 Step01 **完整稿**生成与终稿发声门实跑 | `not_run` | 完整管线远超 3 次底层请求上限；本轮只做 1 次轻量计划真实调用 |
| 真实 TTS 合成（新契约脚本） | `not_run` | 无明确既有授权时先交范围与成本；本轮用既有 `shot_5.mp3` + 受控 WAV 验证 |
| Step02b 真实视频生成 / 付费调用 | `not_run` | 需逐次人工确认 |
| Step02a 真实生图 | `not_run` | 同上 |
| 真实视频里"嘴部是否按提示运动" | `not_measured` | 需要新视频；本轮不宣称同步 |
| Lip-Sync（S08） | `not_run` | 见 `S08-lipsync-not-run.md` |
| 正式采纳/覆盖/发布 | 未发生 | 候选只做隔离评阅，不覆盖正式稿 |

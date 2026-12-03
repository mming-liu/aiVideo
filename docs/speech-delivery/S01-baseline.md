# S01 基线冻结：代码、输入、配置与保护清单

冻结时间：2026-12-03 23:24–2026-12-04 00:10（+08:00）
冻结人：dsh 执行端（本工作包）

> 本文件只记录**本次实测**的身份与状态。凡未实测的项一律写 `not_measured`，
> 不以估时、旧记录或"最近一次成功"替代。

## 1. 代码基线

| 项 | 值 |
|---|---|
| HEAD | `5e58992578047b74b32eaab329fa8918033a8ebf` |
| 分支 | `feat/qc-v2-architecture` |
| 工作树脏文件（实施前） | 见下表（4 个） |

工作树并行修改（**不撤销、不整理**，涉及同一文件先核差异再接线）：

| 文件 | SHA-256 |
|---|---|
| `AGENTS.md` | `606c3721f20ae5db071d592a5eed304d05fa4dbaaa5372ba71c66e16133d3900` |
| `docs/spatial-contract/S07-audit.md` | `8266d04d64694cb8d3d012543f7f545eb36c3dd78cab08375aa0db44bfd2888d` |
| `step02a_frame_gen/execution_plan.py` | `69a0aa1f65686a56605af7bc7686e5a73af8eb2ef0f225fd808572b715d6159b` |
| `tests/step02a_frame_gen/test_m05_plan_consumption.py` | `9b0963b70b8fd6717786bd093840c76b205336ed21543fc763f1b098f21a2ad8` |

> 计划 §2.1 提到的第 5 个脏文件 `step03_tts_audio/parts/speakers.py` **本次实测已不在脏文件里**
> （`git status --porcelain` 无该条目，HEAD 未变）。按"以当前代码为准"处理，不据此恢复或撤销。

本包新增/修改的关键文件在实施时的基线摘要（供前后对照）：

| 文件 | SHA-256（实施前） |
|---|---|
| `step01_script_gen/plan_feasibility.py` | `8ea30ba4290d67f7ba3297bda50bcbccc1c0171adb02482d38ccace18bb92369` |
| `shared/presentation_contract.py` | `59adb8c302f3fdc0104b498f7284889d984083da32210a8c9ce7e9cf03f9d609` |
| `tts/models.py` | `9b62c764e27504e403ab0df7acb0ee0e47739c99091695b4ba8e84b3dd4d4e1b` |
| `shared/execution_semantics.py` | `4c1ef39d0763311307d3d14eaf58b02ed46bc84524afe7157faf0c23946192a2` |
| `step04_merge/timeline.py` | `474e02a1195e72fe28dc3ffd0d2f53bedb3f0be2bd4db84e9c37d2325f6b6dac` |
| `step03_tts_audio/parts/units.py` | `9e7471dbb119328ab4517193a8dede52b50dcb530c5c32bdc1b64858c104cfb5` |

## 2. 输入与正式产物身份

| 项 | 值 | 状态 |
|---|---|---|
| 正式章目录 | `output/锦衣夜行/part_01_杀青州/chapter_001` | 可读 |
| `script_result.json` | sha256 `0a1756a2078bd019bb436c47c46730b80fc9cc1354d0e9aab80e50b6e6e2db26`；sha1 `b855250d0c807cbb830f6158c2eb9516a51f1571` | 与 `step01_commit.json.artifacts` 的 sha1 **一致**（未篡改） |
| `step01_commit.json` | sha256 `8ecb35c70b303b6fcff267c2aecb450066b39d65c291af9917a5a00d76dee7f9` | `COMMITTED`，revision `6cb60fa9…`，run_id `20261126T075410-26828`，采纳时间 2026-12-03T19:08:45+08:00 |
| `step01_adoption.json` | sha256 `97c8faa9c255efeecae0f892384db899a1420b702480b53b089e0c73e68fe4f6` | 采纳凭据 |
| 小说原文 | `锦衣夜行_77119小说.txt`，sha256 `5cea5ad4d02e93ba5e52aef1ff7bf358a5d8bd6445de8aeb662ecd5a60a4c422` | 只读输入 |

### 第 4、5 镜媒体（按**明确路径**核对，不选"最新成功文件"）

| 媒体 | 路径 | 实测时长 | SHA-256 | 状态 |
|---|---|---|---|---|
| 第 4 镜视频 | `chapter_001/clips/clip_4.mp4` | 5.041667 s（ffprobe） | `bb81fc9e7cbda5a1a99831b4914aea75cee42b47117cf9c2c10dae7b4736824a` | 可用 |
| 第 5 镜视频 | `chapter_001/clips/clip_5.mp4` | 6.041667 s（ffprobe） | `2ba82a287de1f17c60df3fd19404fd13eb94411a5a1d8343382fe39aa2103d86` | 可用 |
| 第 5 镜人声 | `chapter_001/audio/shot_5.mp3` | 4.240 s（ffprobe） | `d214956c881649f5e368d86cdf16b4b20285ec5d68b580659d29404ad1ae27ad` | 实测可用 |
| 第 5 镜人声身份 | `chapter_001/audio/shot_5.mp3.identity.json` | `audio_identity.v2`，`script_revision=6cb60fa9…`，`source=in_place`，`artifact_hash=d2149…` | — | **身份核验通过**（边车摘要 == 文件摘要） |
| 第 4 镜人声 | — | — | — | `missing`（第 4 镜无对白/无音轨） |

第 5 镜人声边车读数：`unit_id=shot-5`、`kind=dialogue`、`provider=dashscope_qwen31`、
`model_id=qwen-audio-3.1-tts-flash`、`speaker=longhao_v3.1`、`voice_role=杨旭`、
`planned_window=[0.0,6.0]`、`duration_sec=4.24`、`rate_applied=false`。

### 计划声音（当前 revision）

`chapter_outline`（内嵌于 `script_result.json`）：`dialogue_lines` 4 条（D1–D4）、
`narration_lines` 0 条、`voice_units` 6 条（d01–d04 对白 + n01/n02 旁白声明）、
`plan_contract_version=5`。**没有** `speech` 块 ⇒ 本包口径下为
`legacy_unclassified`（保持旧消费，不推断心声）。

## 3. 有效配置（只记录，不含凭据）

来源：`.env.content` 键值 + 进程环境（本次 shell 未设覆盖）。**这是本次核查环境的配置，
不代表其他执行会话**。

| 项 | 值 | 来源 |
|---|---|---|
| `VIDEO_PROVIDER` | `volcengine` | `.env.content` |
| `VIDEO_REFERENCE_MODE` | `image` | `.env.content` |
| `VIDEO_MODEL_VOICE` | `0` | `.env.content` |
| `TTS_PROVIDER` | `dashscope_sdk` | `.env.content` |
| `TEXT_PROVIDER` | `agent_plan` | `.env.content` |
| `AGENT_PLAN_TEXT_MODEL` | `deepseek-v4.1-flash` | `.env.content` |
| `VIDEO_MODEL` | 未在 `.env.content` 显式设置 | 走模型注册表/默认值，本包不切换 |
| 合并声音模式 | `tts_mix` | 计划 §2.1 核查值；本包不改 |

## 4. 保护清单（执行前后都要核对）

实施期间**不得**改动其内容与身份：

1. 小说原文 `锦衣夜行_77119小说.txt`（SHA-256 见 §2）；
2. 正式章 `script_result.json`、`step01_commit.json`、`step01_adoption.json`（sha256 见 §2）；
3. 第 4/5 镜视频与人声媒体（sha256 见 §2）；
4. 上述 4 个并行脏文件（内容不改，必要时只在**局部接线点**追加）；
5. `docs/spatial-contract/`、`AGENTS.md` 现有章节语义。

本包允许的确定性派生变化：新增 `shared/speech_execution.py`、`docs/speech-delivery/`、
测试夹具；以及在 S03–S06 责任文件里的接线改动（逐项记录在证据索引）。

## 5. 受控样本（纳入版本管理，自足、匿名）

| 样本 | 位置 | 内容 |
|---|---|---|
| 单人「先饮后说」合法基线 | `tests/shared/test_speech_execution.py::make_script` | 角色「甲」、播出文本「桥已修好」、8 s 镜头；窗口 `[3,8)`、占嘴 `[0,2)` |
| 同人同时饮水与对白（拒收对照） | 同上，`test_same_actor_drinking_while_speaking_is_rejected_with_location` | 占嘴改为 `[4,5)` ⇒ 定位到甲 / D1 / 重叠 `[4,5)` |
| 听者进食、他人说话 | 同上，`test_other_person_drinking_does_not_block_the_speaker` | 不误拦、不换说话人 |
| 心声 / 旁白 / 画外实际对白 | 同上，`test_inner_monologue_may_drink_and_speak` / `test_narration_needs_no_mouth_motion` / 语义词表 | 三者语义不混用 |
| 跨镜承载 | 同上，`test_measured_overflow_across_shots_uses_conservative_total` | 连续映射、不重复播放 |
| 旧稿 | 同上，`test_legacy_plan_is_unclassified_not_rejected` | `legacy_unclassified`，不阻断、不伪造 |

现场数据（第 1 章第 4/5 镜）**只用于专项回放**，不进入基础测试的默认依赖。

## 6. 与计划 §2.2 的差异（以本次实测为准）

| 计划原文 | 本次实测 | 处置 |
|---|---|---|
| "现有 `step03_duration_audit.json` 对应另一 revision `bd8880a5…`，仅有 3.8 秒估时，真实音频为空" | 章根 `step03_duration_audit.json` 的 `script_revision` 已是 `6cb60fa9…`，`units[0]` = shot-5：`planned_est_sec=3.8`、`actual_wav_sec=4.24`、`state=confirmed`、`measurement=ffprobe`、`audio_sha256=d2149…`（与 §2 一致） | 以本表为准：**真实音频存在且可核验**，`3.8 s` 是估时而非实测。S05/S07 用它作"已实测"样本 |
| 工作树脏文件含 `step03_tts_audio/parts/speakers.py` | `git status` 无该条目 | 不撤销、不恢复；按当前代码实施 |

## 7. 未实测项（明确记账）

- 第 1 章第 4 镜：无对白、无音轨 ⇒ 声音相关断言不适用于它（`not_applicable`）；
- D2–D4 与 n01/n02：只有声明，**没有**本轮实测音频（`not_measured`）；
- 视频侧"嘴部实际是否按提示运动"：未做视觉核验（`not_measured`）；已有 `clip_5.mp4` 只作
  基线素材，不宣称与第 5 镜人声同步；
- Lip-Sync（S08）：未运行（`not_run`，依赖权重/GPU/授权，见 S08 记录）。

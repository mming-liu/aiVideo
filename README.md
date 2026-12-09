# aiVideo - AI 短视频生成流水线

将中文小说文本转换为约 60 秒的抖音竖屏视频（古风权谋卧底风格）。

> ⚠️ **时效声明（2026-10-01 核实）**：本文正文是 **2026-08-16** 的快照。流水线在 08-16 之后
> 有多次架构与契约变更（step02 拆为 2a/2b、`--chapter/--book/--book-name` 运行范围、
> 计划层契约、BEST-GUARD 选稿、审计/修复双通道）。**"默认值"一栏是代码默认，不等于当前生效配置**——
> 判断现场行为一律以 `.env.content` 为准（或用 `git diff .env.content` 对账）；
> 架构与判据的当前权威是 [AGENTS.md](AGENTS.md)，场景入口见 [docs/](docs)；
> 原根目录问题史/待办已归档至 [docs/archive/](docs/archive/README.md)（仅溯源，非现状依据）。
> 已知与现状不符处：供应商清单、`chapter_reader` 调用方式、`MERGE_*` 与 `VIDEO_*` 的部分说明。

## 目录

- [快速开始](#快速开始)
- [环境配置](#环境配置)
- [流水线](#流水线)
- [环境变量详解](#环境变量详解)
- [Claude Code 命令](#claude-code-命令)
- [输出目录结构](#输出目录结构)
- [常见问题](#常见问题)

---

## 快速开始

### 1. 安装依赖

```bash
pip install -r requirements.txt
# 系统还需安装 ffmpeg 并加入 PATH
```

### 2. 配置环境变量

复制并配置 `.env.content` 和 `.env.keys`：

```bash
# .env.content - 内容参数
NOVEL_NAME=锦衣夜行
NOVEL_CHAPTER=1
BOOK_INDEX=1
BOOK_NAME=杀青州
OUTPUT_BASE=./output/video

# .env.keys - API Keys
DEEPSEEK_API_KEY=sk-xxx
AGNES_API_KEY=xxx
DASHSCOPE_API_KEY=xxx
```

### 3. 运行流水线

```bash
# 阶段1: 小说 → 分镜 JSON
python step01_script_gen/main.py

# 阶段2a: 分镜 → 首帧/尾帧/关键帧图片
python step02a_frame_gen/main.py

# 阶段2b: 图片 → 视频片段
python step02b_video_gen/main.py

# 阶段3: 旁白 → 语音音频
python step03_tts_audio/main.py

# 阶段4: 片段 + 音频 → 最终 MP4
python step04_merge/main.py
```

---

## 流水线

```
小说文本 (.txt)
    → step01_script_gen/main.py  → script_result.json（分镜 + 旁白 + 角色）
    → step02a_frame_gen/main.py  → 首帧/尾帧/关键帧图片
    → step02b_video_gen/main.py  → vimax_working/shots/<idx>/video.mp4
    → step03_tts_audio/main.py   → audio/narration.mp3
    → step04_merge/main.py       → final.mp4
```

**调试技巧：**
- 阶段2拆分为2a和2b，可先运行2a检查图片质量，确认OK后再运行2b
- 阶段2a 调试指定分镜：`--shots 3 --all-frames` 一次生成该镜全部图片（首帧+尾帧+全部关键帧，覆盖 idx>=2 的 Mode B 跳过，会浪费额度）；`--frames ff,lf,kf0` 逐图选择（`ff`=首帧 / `lf`=尾帧 / `kf`=全部关键帧 / `kf0,kf1...`=指定关键帧，不指定则默认 Mode A/B 行为）
- 每个阶段脚本都有交互式确认提示
- `VIDEO_REFERENCE_MODE=text` 时跳过分帧环节，直接文生视频

---

## 环境变量详解

### 核心配置（必需）

| 变量 | 说明 | 示例 |
|-----|------|------|
| `NOVEL_NAME` | 小说名（用于输出目录） | `锦衣夜行` |
| `NOVEL_CHAPTER` | 章节序号（命令行 `--chapter` 可覆盖） | `1` |
| `BOOK_INDEX` | 部序号（小说内第几部，命令行 `--book` 可覆盖） | `1` |
| `BOOK_NAME` | 部名（拼入目录名，命令行 `--book-name` 可覆盖） | `杀青州` |
| `OUTPUT_BASE` | 输出根目录 | `./output/video` |

### 供应商选择

| 变量 | 说明 | 可选值 |
|-----|------|-------|
| `TEXT_PROVIDER` | 文本生成 | `deepseek`（代码默认）, `dashscope`, `agnes`, `agent_plan` |
| `VIDEO_PROVIDER` | 视频生成 | `agnes`, `dashscope`, `dashscope_http`, `bailian`, `volcengine`, `minimax`, `agent_plan` |
| `IMAGE_PROVIDER` | 图片生成 | `agnes`（代码默认）, `bailian`, `volcengine`, `minimax`, `agent_plan` |
| `TTS_PROVIDER` | 语音合成 | `dashscope_sdk`, `dashscope_http`, `openai`, `openai_compat`, `dashscope_qwen3`, `voice_design` |

> 上表是**已注册**的 provider（`register()` 调用为准）。当前 `.env.content` 生效值是
> `TEXT_PROVIDER=agent_plan` / `IMAGE_PROVIDER=agent_plan` / `VIDEO_PROVIDER=volcengine`；
> step01 另有**审计与修复分通道**：`AUDIT_TEXT_PROVIDER` / `REPAIR_TEXT_PROVIDER` 可各自指定。

**DeepSeek（TEXT_PROVIDER=deepseek）走 Responses API：**
- 模型 `deepseek-v4-flash` → `POST https://api.deepseek.com/responses`（结构化输出）
- 使用 `reasoning.effort=none` 关闭思考模式（防止 CoT 吃光 token 导致空输出）
- 使用 strict `json_schema` 结构化输出（schema 定义在 `_text_gen/deepseek_schema.py`），分镜/钩子/角色/场景分析的 JSON 天然合法
- 其他模型（`deepseek-v4-pro`/`deepseek-reasoner`）自动回退 Chat Completions

### 分镜生成（step01）

| 变量 | 说明 | 默认值 |
|-----|------|-------|
| `SHOT_COUNT_MIN` | 分镜数最小值（软护栏，仅校验提示，不进入 prompt） | `6` |
| `SHOT_COUNT_MAX` | 分镜数最大值（软护栏） | `25` |
| `CHARACTER_EXTRACTION_ENABLED` | 角色提取 | `1` 开启 |
| `HOOK_ENABLED` | 钩子分镜 | `1` 开启 |
| `GAP_ANALYSIS_ENABLED` | 间隔分析 | `0` 关闭 |

> 注：v4.1 起镜头数由 LLM 决定，`SHOT_COUNT_MIN/MAX` 仅作 validation 的 sanity 软护栏（代码默认 4–40，.env.content 覆盖为 6–25）。

### 视频生成（step02）

| 变量 | 说明 | 默认值 |
|-----|------|-------|
| `VIDEO_SIZE` | 画面尺寸（9:16 竖屏） | `720*1280` |
| `VIDEO_DURATION` | 单镜头默认时长(秒) | `6` |
| `VIDEO_CONCURRENCY` | 视频并发数 | `6` |
| `VIDEO_MAX_RETRIES` | 单镜头最大重试次数 | `3` |
| `VIDEO_REFERENCE_MODE` | 参考图模式 | `text` |

**VIDEO_REFERENCE_MODE 选项：**
- `text` - 文生视频（跳过帧图片，纯 prompt 生成，推荐）
- `image` - 图生视频（需先运行 step02a 生成帧图片）
- `r2v` - 参考图生视频（使用 reference_paths 保持角色/道具一致性，最多5个参考图）

**VIDEO_STYLE 选项（13种）：**
- `gufeng` - 古风真人（默认）
- `ghibli` - 吉卜力动画
- `healing` - 治愈系插画风
- `fairy_tale` - 童话绘本风
- `oil_painting` - 油画电影风
- `pixar` - 皮克斯3D卡通
- `clay` - 粘土定格风
- `absurd` - 荒诞卡通风
- `sketch` - 孩童草稿风
- `disney` - 迪士尼童话风
- `flat` - 扁平矢量风
- `ink_painting` - 国风水墨动画
- `anime` - 二次元漫剧

### TTS 语音（step03）

| 变量 | 说明 | 默认值 |
|-----|------|-------|
| `DASHSCOPE_TTS_RATE` | 全局语速倍率（timecode 估时 + 台词容量提示 + step03 合成共用；1.0=中性，<1 更慢） | `1.0` (0.5~2.0) |
| `DASHSCOPE_TTS_VOLUME` | 音量 | `50` (0~100) |

### 片段合并（step04）

| 变量 | 说明 | 默认值 |
|-----|------|-------|
| `FFMPEG_BIN_DIR` | FFmpeg 所在目录（留空走系统 PATH） | 系统 PATH |
| `FFMPEG_AUDIO_VOLUME` | 旁白音量增益 | `5dB` |
| `CLIP_SOURCE` | 视频来源 | `vimax` |
| `MERGE_MODE` | 合并模式（2026-08 起仅 native） | `native` |
| `VIDEO_MODEL_VOICE` | 视频模型自带语音（对话/背景音） | `1` |

**MERGE_MODE（2026-08 起唯一 native）：**
- `native` - 纯视频拼接，保留视频原声（语音/背景音由视频模型生成），只输出 `final.mp4`
- ~~`stretch`/`concat`~~ 已删除：不再按音频时长拉伸，版本A/B双输出已移除

### Bailian (百炼) 模型配置

| 变量 | 说明 | 默认值 |
|-----|------|-------|
| `BAILIAN_T2I_MODEL` | 文生图模型 | `qwen-image-2.0-pro-2026-06-22` |
| `BAILIAN_T2V_MODEL` | 文生视频模型 | `wan2.7-t2v-2026-06-12` |
| `BAILIAN_I2V_MODEL` | 图生视频模型 | `happyhorse-1.0-i2v` |
| `BAILIAN_R2V_MODEL` | 参考生视频模型 | `happyhorse-1.1-r2v` |
| `BAILIAN_VIDEO_RESOLUTION` | 视频分辨率 | `720P` |
| `BAILIAN_VIDEO_RATIO` | 视频比例 | `9:16` |
| `BAILIAN_VIDEO_DURATION` | 视频时长 | `5` (2-15秒) |

---

## Claude Code 命令

在 Claude Code 中直接调用百炼 API 生成图片/视频：

| 命令 | 用途 | 示例 |
|-----|------|------|
| `/text-to-image` | 文生图 | `/text-to-image shot 3` |
| `/image-to-image` | 图生图 | `/image-to-image shot 3` |
| `/ref-to-image` | 参考生图 | `/ref-to-image shot 1,3-5` |
| `/text-to-video` | 文生视频 | `/text-to-video shot 3,5,7` |
| `/image-to-video` | 图生视频 | `/image-to-video shot 0` |
| `/ref-to-video` | 参考生视频 | `/ref-to-video shot 2` |

**分镜指定格式：**
- 单个：`shot 3`
- 多个：`shot 3,5,7`
- 区间：`shot 3-7`
- 省略：默认 shot 0（hook）

---

## 输出目录结构

```
{OUTPUT_BASE}/                    # ./output/video
└── 锦衣夜行/                      # {NOVEL_NAME} 小说级
    ├── global/                    # 全书共享（角色形象跨部统一）
    │   ├── characters_bank/       # 角色注册表 + 肖像
    │   ├── style_bank/            # 风格锚点（Ch1 锁定）
    │   └── chapter_cache/         # 章节文本解析缓存
    └── part_01_杀青州/             # part_{BOOK_INDEX:02d}_{BOOK_NAME} 部级
        └── chapter_001/           # chapter_{NOVEL_CHAPTER:03d} 章级
            ├── script_result.json # 分镜脚本
            ├── final.mp4         # 最终视频（native，语音/背景音由视频模型生成）
            ├── subtitles.srt      # 字幕
            ├── audio/
            │   └── shot_*.mp3     # step03 TTS 逐镜音频（step02 不生成，可选独立运行）
            ├── clips/             # 视频片段
            │   └── clip_*.mp4
            ├── vimax_working/
            │   └── shots/         # 分镜工作目录
            │       └── {idx}/
            │           ├── first_frame.png
            │           ├── last_frame.png
            │           ├── video.mp4
            │           └── keyframes/
            └── stretched/         # 合并临时目录
```

---

## 常见问题

### Q: 如何指定生成特定分镜？

```bash
# 只生成第 3、5、7 分镜的帧图片（step02a）或视频（step02b）
python step02a_frame_gen/main.py --shots 3,5,7
python step02b_video_gen/main.py --shots 3,5,7

# 强制重生成（忽略缓存）
python step02a_frame_gen/main.py --shots 3 --force
python step02b_video_gen/main.py --shots 3 --force

# 一次生成第 3 分镜的全部图片（首帧+尾帧+全部关键帧，覆盖 idx>=2 的 Mode B 跳过；
# 调试整镜视觉检查用，会浪费额度；缓存仍生效，已生成且无改动的图会自动跳过）
python step02a_frame_gen/main.py --shots 3 --all-frames

# 逐图选择：只生成第 3 分镜的尾帧；或首帧 + 第 0 个关键帧
python step02a_frame_gen/main.py --shots 3 --frames lf
python step02a_frame_gen/main.py --shots 3 --frames ff,kf0
```

### Q: 如何指定跑哪一章 / 哪一部？（2026-09-30 起，不必改配置文件）

```bash
# 五个阶段都支持（step01 / step02a / step02b / step03 / step04）
python step02a_frame_gen/main.py --chapter 2                       # 第 2 章 → chapter_002
python step01_script_gen/main.py --chapter 2 --book 1 --book-name 杀青州

# 不传这三个参数 = 沿用 .env.content 的 NOVEL_CHAPTER / BOOK_INDEX / BOOK_NAME
```

- 优先级：**命令行 > shell 环境变量 > `.env.content`**；每次覆盖都会在日志里打印 `[SCOPE]` 一行说明覆盖了什么。
- `--chapter` / `--book` 必须 ≥ 1，非法值直接报错，不会静默回落。
- 章号是全书连续的（第001~1865章），**部目录仍由 `--book`/`--book-name` 决定**（不会从章号自动推导）；
  跑跨部的章时必须一起给，否则产物会落到错误的部目录。
- 目录名 / 请求的章号 / `script_result.json` 里的 `chapter_index` 三方不一致时，下游阶段会直接拒绝启动。

### Q: 如何跳过帧图片直接文生视频？

在 `.env.content` 中设置：
```
VIDEO_REFERENCE_MODE=text
```

### Q: 视频时长如何控制？（2026-08 起不再由音频驱动）

系统自动：
1. step01 由 timecode 按文本/动作估算每个分镜时长，写入 `shot["duration_sec"]`
2. step02b 生成视频时以 `duration_sec` 为时长（不再调用 TTS 测音频时长）
3. 想加长某镜头，改它的 `duration_sec` 即可（或让 LLM 输出的动作分段更长）
4. 合并为 native 模式：直接拼接保留视频原声，不按音频拉伸

### Q: 如何切换导演风格？

在 `.env.content` 中设置：
```
CINEMATIC_STYLE=王家卫  # 或 kubrick, villeneuve, fincher 等
```

### Q: 视频生成失败怎么办？

- 检查 `VIDEO_MAX_RETRIES` 设置（默认3次重试）
- 查看日志 `step02b.log` 或 `step02.log`
- 确认 API Key 余额充足

### Q: 如何调试章节提取？

```bash
python -m shared.chapter_reader 锦衣夜行_77119小说.txt
```

> 顶层 `chapter_reader.py` 兼容层已于 2026-09-06 删除，必须走 `shared.chapter_reader` 模块入口。

### Q: step01 报「DeepSeek 返回文本为空」/ LLM 生成失败？

- 该问题源于 DeepSeek Chat Completions 偶发空 `content`（官方已知）。已迁移到 **Responses API** 规避：
  - `reasoning.effort=none` 关闭思考模式，CoT 不再吃光 `max_tokens`
  - strict `json_schema` 结构化输出，正文必合法 JSON
- 若仍失败，`[WARN] LLM 生成失败（尝试 x/3）` 会自动重试 3 次，错误信息含 `finish_reason`/`status`/`incomplete_details.reason` 便于诊断
- 确认 `DEEPSEEK_MODEL=deepseek-v4-flash`（Responses API 仅支持该模型，v4-pro 回退 Chat Completions）

---

## API Keys 获取

| 服务 | 获取地址 |
|-----|---------|
| DeepSeek | https://platform.deepseek.com/ |
| Agnes AI | https://www.agnes-ai.cn/ |
| DashScope (百炼) | https://bailian.console.aliyun.com/ |

---

*最后更新：2026-08-16（正文快照）；2026-10-01 补时效声明、provider 清单与章节提取命令*
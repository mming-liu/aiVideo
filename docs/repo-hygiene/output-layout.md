# output/ 目录规范与三区物理隔离（G5，2026-12-04 生效）

本文件规定 `output/` 及临时产物区的物理隔离与白名单规则。路径计算的唯一来源是 `shared/paths.py`，
生效的输出根由 `.env.content` 的 `OUTPUT_BASE` 决定（当前为 `./output`）。

## 1. 三区物理隔离

| 分区 | 路径 | 定位 | 生命周期与同步 |
|---|---|---|---|
| **区 A：正式产物区** | `output/<小说名>/` | 已采纳/正式生成的全书资产、各章正式产物与成片发布包 | 长期保留，可同步云盘；**严禁**任何 `_backup_*` / `_candidate_*` / 临时脚本 |
| **区 B：统一临时/实验产物区** | `output/_work/` | 需人工审看、复核或阶段备份的中间产物（试听、候选、备份、调试报告） | 纳入 G5 白名单，可同步云盘；支持按 TTL 清理（带 `accepted.json`/`.keep` 保护标记） |
| **区 C：代码/进程暂存区** | `.tmp/managed/` 与 `.tmp/scratch/` | 测试沙箱、进程缓存、一次性排查脚本（**严禁写 OS `%TEMP%`**） | 仅留本地，不入库、不同步；`.tmp/scratch/` 回合结束即删 |

## 2. 正式白名单与全生命周期布局

`output/` 根目录只允许下列条目：

| 条目 | 说明 |
|---|---|
| `output/<小说名>/` | 合法小说目录（含 `global/` 或 `part_*/` 子目录） |
| `output/_work/` | 区 B 统一临时/实验/备份产物区（由 `shared/paths.py` 计算：`auditions/`、`backups/`、`candidates/`、`debug/`、`episodes/`） |
| `output/INDEX.md` | 只读索引，由 `tools/output_index/` 生成，不手工编辑 |

完整层级结构（由 `shared/paths.py` 定义）：

```text
output/
├── INDEX.md                                 # 只读总索引（python -m tools.output_index）
├── _work/                                   # 【区 B：唯一临时/实验/备份产物区】
│   ├── auditions/<voice_id>/                # 音色试听
│   ├── backups/<YYYYMMDD_HHMMSS>_<tag>/     # 风格切换、指纹升级、预算/账本备份
│   ├── candidates/<novel>/<part>/<ch>/<exp>/# 隔离候选与实验
│   ├── debug/<topic>/                       # 干跑报告、对比表、抽帧拼图、迁移回执
│   └── episodes/<novel>/<part>/<ch>/ep_0k/  # 动态分集下游兼容视图根（junction/symlink 指向 ep_0k）
│
└── <小说名>/                                # 【区 A：正式产物区】
    ├── global/                              # 全书跨部/跨章共享资产
    │   ├── characters_bank/                 # 角色库（按画风隔离）
    │   ├── style_bank/                      # 画风预设与锚点
    │   ├── scenes_bank/                     # 场景库
    │   ├── props_bank/                      # 道具库
    │   ├── objects_bank/                    # 物件库
    │   ├── chapter_cache/                   # 跨章原文提取缓存
    │   ├── voice_registry.json              # 全书角色音色注册表
    │   ├── bgm_bank/                        # 【预留】BGM 曲库
    │   ├── sfx_bank/                        # 【预留】环境音/音效库
    │   ├── fonts/                           # 【预留】随项目打包的中文字体
    │   ├── continuity/                      # 【预留】跨章连续性账本与成本汇总
    │   └── snapshots/                       # 全局快照
    ├── part_NN_<部名>/chapter_NNN/          # 章级正式产物
    │   ├── episode_plan.json                # （启用 EPISODE_SPLIT_ENABLED=1 且 N>1 时）章级事件分集方案
    │   ├── ep_0k/                           # （动态分集时）第 k 集正式产物子树，内部结构同 chapter_NNN
    │   ├── script_result.json、step01_{quality,audit,commit,adoption}.json、chapter_handoff_state.json
    │   ├── step02{a,b}_quality.json、step02{a,b}_*_budget.json、step03_{quality,duration_audit}.json、step04_media_quality.json、voice_state.json
    │   ├── final.mp4、subtitles.srt
    │   ├── audio/、clips/、images/、vimax_working/、stretched/、_resume/、step01_call_bodies/
    │   ├── logs/                            # 运行日志与事件流（受 OUTPUT_LOGS_SUBDIR=1 控制，单 .log 10 MB 自动轮转）
    │   ├── cache/                           # 章级大纲轻量/统一缓存（受 OUTPUT_LOGS_SUBDIR=1 控制）
    │   └── snapshots/                       # 自动快照（受 MAX_SNAPSHOTS_PER_CHAPTER=20 轮转管控）
    └── releases/<release_tag>/              # 【预留】成片终版交付区（与工作态 chapter_NNN 隔离）
```

## 3. 已登记例外

以下存量目录经 G1 盘点后裁决保留，并在 `INDEX.md` 的"已登记例外"中列出。它们不是新增许可，归档须另行裁决。

| 目录 | 理由 |
|---|---|
| `output/step01_ab/` | 冻结外部样本，`tools/p4_*` 与文档引用 |
| `output/video/` | 已于 2026-11-01 退役的旧章节树，仍被部分证据引用，待引用清理后整体归档 |
| `chapter_NNN/_enhancement/`、`chapter_NNN/_production/` | 历史实验与证据区，文档引用；新实验一律落 `output/_work/candidates/` |

## 4. 禁止事项

- 严禁向 OS `%TEMP%`（`$env:TEMP` / `/tmp`）写入项目调试脚本（`.py`/`.ps1`/`.bat`）或试听/媒体产物。
- 一次性排查脚本唯一合法落点是 `.tmp/scratch/<task_tag>/`，**回合结束前必须删除**；同类排查出现第 2 次必须工具化。
- 试听、备份、候选实验、调试报告一律调用 `shared/paths.py` 写入 `output/_work/`；禁止在 `output/` 根或 `chapter_NNN/` 下私建 `_backup_*` / `_candidate_*` 或无关顶层目录。
- 禁止使用 `output/video/` 作为默认根或在代码中硬编码该路径。默认根为 `./output`。
- 禁止手工改写 `script_result.json`、`characters_bank.json` 与已签发门禁中的正式资产路径和哈希；归档/迁移只能用可逆搬移 + SHA-256 核验 + 回执。

## 5. 防回退守护与治理 CLI

| 守护 / 入口 | 位置 | 作用 |
|---|---|---|
| 默认根与代码引用 | `tests/tools/test_output_layout.py` | 默认 `OUTPUT_BASE` 为 `./output`；代码不得引用 `output/video` |
| 根目录与 `_work/` 合规 | `tools/output_index/` | 生成 `output/INDEX.md`，放行 `output/_work/`，列出违规与例外 |
| 综合卫生门禁 | `tools/workspace_size_audit.py gates` | 联检 Ruff、`tools_top_py_ratchet`、`output_layout`、`scratch_leftover` 与水位 |
| `output/` 审计/迁移/清理 | `tools/workspace_size_audit.py output-audit \| output-migrate \| output-prune` | 5 类违规审计；迁移/清理必须先干跑 `--manifest-out` 冻结清单（逐项源/目标/动作、文件数、字节数，含 `manifest_sha256`）→ 人工核对 SHA-256 → 带 `--manifest <清单> --expect-sha256 <sha>` 执行 `--apply`（裸 `--apply` 拒收；只操作清单内条目；正式布局、`.keep`/`KEEP`、`accepted.json`、链接/重解析点一律受保护跳过） |
| `%TEMP%` 遗留排查 | `tools/workspace_size_audit.py discover --include-system-temp` | 只读盘点明确归属本项目的 `%TEMP%` 脚本与 `aiv_*` 目录，不触碰第三方文件 |

## 6. 维护

- 找图：先看 `output/INDEX.md`，或运行 `python -m tools.output_index` 重新生成。
- 新增产物入口时，路径必须经 `shared/paths.py` 计算；不得自行拼接 `output/...`。

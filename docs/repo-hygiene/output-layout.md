# output/ 目录规范（G4，2026-11-29 生效）

本文件规定 `output/` 下允许存在的内容。路径计算的唯一来源是 `shared/paths.py`，
生效的输出根由 `.env.content` 的 `OUTPUT_BASE` 决定（当前为 `./output`）。

## 1. 正式白名单

`output/` 根目录只允许下列条目：

| 条目 | 说明 |
|---|---|
| `output/<小说名>/` | 小说目录，当前为 `锦衣夜行/` |
| `output/INDEX.md` | 只读索引，由 `tools/output_index/` 生成，不手工编辑 |

小说目录内的标准结构（由 `shared/paths.py` 定义）：

```text
output/<小说名>/
├── global/                       全书共享（characters_bank/、style_bank/、scenes_bank/、props_bank/、objects_bank/、chapter_cache/）
└── part_NN_<部名>/chapter_NNN/   章级产物
    ├── script_result.json、step01_adoption.json、step01_commit.json、step01_quality.json、step01_audit.json、chapter_outline.cache.json
    ├── snapshots/                采纳前后的快照与回滚包（如 step01_previous.zip）
    ├── images/                   派生副本（非原图，索引中标注为"派生副本"）
    ├── vimax_working/            分镜工作目录（shots/<n>/ 为原图来源）
    ├── _resume/                  续跑输入（resume.py 读取，勿移动）
    └── *.log                     运行日志
```

## 2. 已登记例外

以下存量目录经 G1 盘点后裁决保留，并在 `INDEX.md` 的"已登记例外"中列出。它们不是新增许可，
归档须另行裁决。

| 目录 | 理由 |
|---|---|
| `output/step01_ab/` | 冻结外部样本，`tools/p4_*` 与文档引用 |
| `output/video/` | 已于 2026-11-01 退役的旧章节树，仍被部分证据引用（如 `_production` 的 S26 记录），待引用清理后整体归档 |
| `chapter_NNN/_enhancement/`、`chapter_NNN/_production/` | 实验与证据区，文档引用；不属于当前正式结果 |

## 3. 禁止事项

- **临时、测试、小样、演练、备份一律写入 `.tmp/`**（或测试内的 `tmp_path`），禁止平铺进 `output/` 根目录。
- 禁止把新的单次实验目录命名为 `output/<任意名>/` 放在根下。
- 禁止使用 `output/video/` 作为默认根或在代码中硬编码该路径。默认根为 `./output`。
- 禁止手工改写 `script_result.json`、`characters_bank.json` 与已签发门禁中的正式资产路径和哈希。
- 归档只能用"移入隔离目录 + manifest.json"的可逆方式，禁止直接删除。

## 4. 防回退守护

| 守护 | 位置 | 作用 |
|---|---|---|
| 默认根与代码引用 | `tests/tools/test_output_layout.py` | 默认 `OUTPUT_BASE` 为 `./output`；代码（非注释与 docstring）不得再引用 `output/video` |
| 根目录合规 | `tools/output_index/` 生成的 `INDEX.md` 末节 | 列出根目录违规条目与已登记例外 |
| 索引与原图标注 | `tools/output_index/` | 派生副本与候选/实验不冒充原图 |

## 5. 维护

- 找图：先看 `output/INDEX.md`，或运行 `python -m tools.output_index` 重新生成。
- 新增产物入口时，路径必须经 `shared/paths.py` 计算；不得自行拼接 `output/...`。

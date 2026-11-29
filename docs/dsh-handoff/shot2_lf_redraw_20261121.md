# dsh 下发任务书：重抽 shot2 尾帧（单张 Step 02a 真实生成）

## 一、目标与成功判据

**目标**：只重抽 shot2（第 2 镜）的尾帧（last_frame / LF）**一张**，用当前生效的图片模型，刷新权威帧与 `images/` 副本两处，通过既有 QC，并更新图片预算账。

**成功判据**（逐项核对，不能只看退出码）：
1. 真实生成 **恰好 1 张**，仅 shot2 的 LF；首帧（FF）及 shot1 的两张已锁帧 **零 POST**（锁保跳过）。
2. 门禁重签为**零模型调用**（`model_sends=0`），脚本字节不变（sha1 `17719bd8…`）。
3. 新帧 QC 通过；`vimax_working/shots/2/last_frame.png` 与 `images/shot_2_lf.png` 两处像素一致（逐像素 diff=0）。
4. 图片预算账 `used` 33 → 34（+1），`pending=0`。
5. 改动提交并推送 Gitee / GitHub 双远端。

**非目标（本任务明确不做）**：
- 不生成 shot2 以外的任何镜头帧，不生成 shot3 FF、不补 21 张从未生成帧。
- 不生成/不刷新参考资产（人物肖像、场景、道具）。
- 不碰已锁的 shot1 FF/LF、shot2 FF；不删任何 `.lock_frame_*`。
- 不进 step02b，不做视频生成（那是另需逐次人工确认的费用红线）。
- 不改任何 step01 脚本内容、不改门禁判据语义。
- 不碰工作树里三份未跟踪文件：`docs/dsh-handoff/offline_dispatch_20261118.md`、`docs/dsh-handoff/session-reuse-lock-screen-decision-20261116.md`、`baselines/2026-11-12-pre-layered/s06_ab/tools/__pycache__/`。

## 二、授权与费用（已核对）

- 用户 2026-11-21 明确指令「让 dsh 抽 shot2 尾帧」，镜头与帧别均已指定。
- 数量 1 张；生效模型 `IMAGE_PROVIDER=volcengine` + `VOLCENGINE_T2I_MODEL=doubao-seedream-5-0-lite-260128`（`.env.content` 实测）；按注释估算约 0.22 元/张。
- 属**小范围单张生成**（非批量、非扩量、非切换更贵模型），按 AGENTS.md Step 02a 口径在已授权范围内，不需另行报价确认。
- 预算账 `step02a_image_budget.json`：used 33 / limit 172，余量 139，容纳 1 张无压力。

## 三、基线与现状（已由我方独立核实）

- 仓库 HEAD `0b53f67`，工作树仅上述三份未跟踪文件。
- 现稿 `output/锦衣夜行/part_01_杀青州/chapter_001/script_result.json`：revision `0afa8074…`、13 镜、76.75s；脚本 sha1 `17719bd8…`。
- 门禁现状：`step01_commit.json` 的 `rule_source_fingerprint=8050857f18c1877f`，而当前判定源码指纹为 `81a6566874e99b99`（11-19/11-20 多批改判定源码提交所致，脚本字节未变）。**未重签前 step02a 真实入口会被上游质量门拒绝**：`QualityGateError: ... report=8050857f… current=81a65668…`。
- shot2 帧锁：`vimax_working/shots/2/.lock_frame_first_frame` 存在（首帧锁保）；`last_frame.png` 为 11-09 08:06 旧图、未锁、哈希失配（`_plan_frame_state` 报 `generate`）。
- dsh 已于 11-21 用 `--print-refresh` 演练过重签：重算质量门 `PASS`/`blocking=false`（0 blocking）、新指纹 `81a6566874e99b99`、审计 `status=ok`、`input_revision` 与脚本一致、manifest `COMMITTED`、`model_sends=0`。

## 四、执行步骤（按依赖顺序）

### S1. 零调用门禁重签（真实生成的前置，必须做）

先用演练确认无意外，再正式落盘：

```bash
# 演练（只读 stdout，不落盘）——预期 PASS / 0 blocking / model_sends=0
python tools/production_context.py --receipt "output/锦衣夜行/part_01_杀青州/chapter_001/step01_adoption.json" --refresh-gate --print-refresh

# 正式落盘（只改写四份门禁产物的指纹/重验字段，脚本字节不动）
python tools/production_context.py --receipt "output/锦衣夜行/part_01_杀青州/chapter_001/step01_adoption.json" --refresh-gate
```

- 责任文件：`tools/production_context.py`；产物 `step01_commit.json` / `step01_adoption.json` 等四份门禁文件。
- 核对：重签后 `rule_source_fingerprint` 变为 `81a6566874e99b99`；`model_sends=0`；脚本 sha1 仍 `17719bd8…`。
- 若演练出现 blocking ≠ 0 或指纹异常，**停止并报告**，不得强行落盘、不得跳过门禁去生成。

### S2. plan-only 确认「只有 shot2 LF 会写」

```bash
python step02a_frame_gen/main.py --shots 2 --frames lf --plan-only
```

- 责任文件：`step02a_frame_gen/main.py`（`--frames lf` 只选尾帧，见文件头用法第 12 行）。
- 核对 `_plan_only_report`：实跑将写文件列表**只含** shot2 的 `last_frame.png`（及 `images/shot_2_lf.png`）；首帧与 shot1 两帧计为 `locked`（真实运行零 POST）。
- 若计划里出现任何 shot2 LF 以外的 `generate` 项，**停止并报告**，不得继续真实生成。

### S3. 真实生成单帧

```bash
python step02a_frame_gen/main.py --shots 2 --frames lf
```

- 生效模型必须为 `doubao-seedream-5-0-lite-260128`（不得覆盖 / 切换）。
- **不得加 `--force`、`--all-frames`**（会扩量或触碰锁保帧）。
- 发送前脚本身份重验须通过；若中途身份失配，停止并报告。

### S4. 验收与记账

1. 核对真实 POST 计数 = 1，且对象为 shot2 LF；锁保帧 POST = 0。
2. QC：`last_frame_qc_log.json` 状态 passed；相邻状态/构图与 shot2 首帧连续。
3. 双副本：`vimax_working/shots/2/last_frame.png` 与 `images/shot_2_lf.png` 逐像素一致。
4. 预算账 `step02a_image_budget.json`：`used=34`、`pending=0`，`generated_ok=34`。
5. 更新/生成一份简短验收记录到 `docs/step01-layered-execution/`，写明命令、POST 计数、QC、指纹、预算前后值、双副本一致性证据。
6. 提交并推送双远端；提交信息注明「重抽 shot2 尾帧（单张）」。

## 五、边界与故障处理

- 门禁重签失败 / blocking ≠ 0：停止，报告原文，不改判据、不绕过门禁。
- plan-only 出现非预期 generate 项：停止，报告，不生成。
- 真实调用失败（配额拒绝 / 传输失败 / QC 拒绝）：不重试超过 1 次；如实记入预算账 outcomes；不手工采纳失败产物；停止并报告。
- 任何阶段都不得改动三份未跟踪文件，不得重置 / 覆盖他人改动（含 awesome-seedance）。
- 门禁重签会改写四份门禁产物——这是抽帧的必要零调用前置，属本任务授权范围；除此之外不碰其他正式产物。

## 六、验收证据清单（交付时必须给出）

- S1 演练与落盘输出（指纹、PASS、blocking=0、model_sends=0、脚本 sha1）。
- S2 plan-only 报告片段（写文件列表只含 shot2 LF、锁保帧零 POST）。
- S3 真实运行日志（POST 计数、模型名、脚本身份重验）。
- S4 QC 日志、双副本像素 diff、预算账前后值、验收记录路径、提交 hash 与双远端指针。

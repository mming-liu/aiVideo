# Step01：cd0f7faf 冻结稿禁网恢复核验

**结论：冻结稿身份和 WP8 选靶均已验证；现有原生入口不能无损恢复这个断点。** 原生恢复预检返回可复用，但真正进入提交后，首次投影改写 S08 的 char_layout。旧审计因此被正确拒收，入口转而请求全量审计。实验在送审前拦停，未补抽，也未把独立的 WP8 预览当作原生续跑。

## 基线和输入

- 核验代码：99fc67dca8fdaaa4ce7aa205d56aa690458b0461；历史运行：20261214T212550-27800。
- CP4（第 1 轮）中的 script 与 07-repair-input.json 均为 cd0f7faf5173；CP4 内嵌 audit 对应前一份稿 8c9931714528，不是当前稿的审计。audit-verdict-06.json 是与 cd0f7faf5173 匹配的历史增量终审结果。
- 使用原运行冻结的原文、规划和角色、场景、道具资产上下文。第一轮已接纳镜头 S08、S13 取自原生事务诊断，不靠人为选择。历史记录与本轮输入字节未变。
- 作为输入锚点：07-repair-input.json SHA-256 7fdc44cabc0f044804b3f4840b4bb7ae8f7394b97b77e49983a606b5b7bb38c7；audit-verdict-06.json SHA-256 e94d17f727479e691f183aa948b1d8ddd848ca7fbe756ff6af16c4dca765f7ed。

## 对照结果

| 核验点 | 实际结果 |
|---|---|
| 原生 project_for_commit 默认投影 | 0009abaa2729；逐镜比对只改了 S08 的 char_layout |
| 原生 project_for_commit 显式传入 S08/S13 | cd0f7faf5173，完整 revision 与冻结稿逐字一致 |
| 历史增量审计的来源与请求身份 | 均重算一致。改动镜 S08/S13，作用域 7、8、9、12、13、14；原生复用判定接受这组历史身份 |
| 审计拒收对照 | 新投影稿拒于 input_revision；同稿改成首轮全量送审身份拒于 content_identity；同稿修改来源原文拒于 source_identity |
| 原生 resume.run 的 dry_run | 返回 0，audit_reusable=true（此处只核对来源身份） |
| 原生 resume.run 实际进入 _commit_step01_outputs | 第一个送审点的 revision 已变成 0009abaa2729；缓存拒绝键 input_revision；下一步是全量审计而非恢复 WP8。在发起调用前拦停 |
| 冻结稿确定性阻断 | WP8 收集去重后 1 条：S04 time_of_day_jump；提交质量门读数一致 |
| 冻结稿语义阻断 | S09/lf model_audit_FACT_MISSING 与 S09/kf2 model_audit_PROP_CONTINUITY，合计 2 条；实际 WP8 将 S09/S10 组成联动组 |
| 冻结稿 WP8 请求预览 | 实际选靶 S04、S09、S10；S04 的 write_mode 为 time_of_day，其他镜不套用。OpenCode Go 请求构建到 84,841 B，SHA-256 b51cc97fd089dbef4aef23a5ba3efc41aa4e6dbdfed96ed61b84df92c10105a1；未发送，也未提供替代模型答卷 |
| 正式交付验收 | 未生成三件套或 manifest；原生回读明确拒于 commit manifest missing。不是新一轮终审或提交 BLOCK 的结论 |

## 根因与边界

1. [提交入口](../../step01_script_gen/orchestrator/commit.py#L726) 每次将 repaired_shot_indices 初始化为空。成功镜头的效果集合在原提交进程内累积；[提交投影](../../step01_script_gen/orchestrator/finalize.py#L915) 则依赖这组状态，避免重做已经接纳的布局。当前恢复入口只传稿件与来源 revision，不传该效果集合；仅存稿件不足以重建当时提交状态。
2. [恢复预检](../../step01_script_gen/resume.py#L786) 使用投影前稿件核对来源身份。实际提交则在投影后核对完整请求身份。即使单独保住 revision，历史增量结论仍不能冒充新进程首轮全量审计；本轮没有关闭任何身份判据、写入伪造缓存或修改审计结果。
3. 从 CP4 第 1 轮按原上限 3 轮计算，名义剩余 2 轮。本次诊断为原生入口设置上限 2，未发任何调用；不能据此声称跨进程恢复已经保存第 1 轮效果、完整调度状态或历史审计上下文。

在生产修复流程未改前，把这个样本限定为**冻结稿 WP8 验证**，不要按原生断点续跑放行。若以后做原生恢复，应先让预检和实际送审使用同一再投影结果，恢复并校验已接纳镜头状态、审计上下文和轮次预算；任何身份失配在发起请求前明确停机。

本次仅写隔离证据和本报告：模型请求 0，网络传输尝试 0，隔离区外写入尝试 0。未改生产代码、门禁或正式产物；未启动 W2、Step02a/02b/TTS 或第 31 阶段。41 项保护文件和 3,017 份实验 C 原件的摘要核验无差异。归档不含原文、原始模型答卷、私有路径或请求正文。

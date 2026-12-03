# S07：只读空间体检与隔离候选验收

范围：第 1、2 章正式脚本的只读检查；第 4 至 6 镜的离线候选。零模型调用，未生图，未改正式产物。

## 1. 只读体检（正式章）

| 项 | 第 1 章 | 第 2 章 |
|---|---|---|
| `spatial_contract.version` | 缺失（旧格式） | 缺失（旧格式） |
| 镜头数 | 14 | 14 |
| `scene_objects` | 杨家别业小舟（船，4.5×1.3 米）、杨家马车（车，3.5×1.6 米） | 无 |
| 帧条目含 `presence` | 0 | 0 |
| 帧条目含 `support.id` | 59 | 46 |
| 空间 findings（v1 检查） | 0（未验证任何空间关系） | 0（未验证任何空间关系） |

结论：正式章没有空间登记。`support.id` 共 59 条（第 1 章），它们引用未登记的空间实例（例如 `boat_demo_1`）。若日后直接启用契约而不登记这些空间，它们会全部被判为非法绑定（`spatial_ref_unknown`）。启用前需要先登记。

## 2. 第 4 至 6 镜候选（仅落候选，未采纳）

文件：`docs/spatial-contract/candidates/S07-shot5-candidate.json`，状态 `pending_review_not_adopted`。

- 范围：第 4、5、6 镜的 ff 与 lf 两帧，以及第 5 镜的 `frame_coverage`。关键帧未编写（空数组，检查器跳过）。第 4 镜与第 3 镜的连续性未核对，因此第 4 镜不声明 `spatial_continuity`。
- 空间实例 `boat_demo_1`，关联 `scene_object` 「杨家别业小舟」，区域为正式数据中的承载面名：「前舱木甲板内侧」「中舱」。
- 杨旭在第 4 至 6 镜都位于「前舱木甲板内侧」。听香在第 4、6 镜位于「中舱」且在画中。
- 第 5 镜（船头中近景）：杨旭在画中；听香在船上但不在画内，`presence=present`、`on_screen=false`、`visibility_reason=outside_frame`；`frame_coverage` 的排除区域为「中舱」。
- 跨镜连续性：第 5 镜声明与第 4 镜连续，第 6 镜声明与第 5 镜连续，两者都没有位置或在场变化，因此不需要转移记录。
- 校验：候选片段经 `spatial_contract_findings` 检查，结果为 0 条 finding。
- 反例（变异检查）：把第 6 镜的听香改为无转移依据的 `absent`，检查器报告两条 `spatial_transition_missing`，角色为听香。证明跨镜路径有效。
- 尺寸锚点：候选上下文下，第 4 至 6 镜的首尾帧都注入「长4.5米、宽1.3米」。

采纳前需要人工评阅：区域命名与原文是否一致、第 5 镜听香是否确实在画外（画面范围由评阅确认）、以及第 4、6 镜的关键帧仍需另行编写。

## 3. 隔离规则验收

`tests/step02a_frame_gen/test_s07_candidate_isolation.py`（4 项）：
- 候选尺寸只来自候选规格。测试中 `script_file` 与 `chapter_dir` 被替换为会报错的函数，证明没有读取正式章目录。
- 候选的空间实例缺少对应 `scene_object` 时，明确阻断，不回填。
- 带空间字段的镜头缺少空间上下文时，明确阻断，不回退。
- 不带空间字段的旧镜头仍按原口径降级。

## 4. 五条离线完成判据（原计划）

| 判据 | 结果 | 依据 |
|---|---|---|
| 1. 合法局部取景、遮挡、人物离场、时间跳跃可通过 | 通过 | `test_spatial_contract.py` 的合法路径用例；`test_spatial_repair_authorization.py` 的回放正例 |
| 2. 有结构化证据的连戏矛盾被拒收，并指出角色、空间、帧位与字段 | 通过 | `test_collect_structured_issues_reports_spatial_finding_with_location`；真实入口回放中无依据删去同空间人物被重验拒收 |
| 3. 空间规格与参考进入实际发送请求，预检与实跑一致 | 通过 | `keyframe_base_refs` 与 `assemble_keyframe_refs` 由计划与生成端共用；`test_plan_and_generation_send_the_same_keyframe_refs` 逐项比对；`test_kf_only_run_with_existing_first_frame_matches_the_plan` 覆盖磁盘已有首帧、只请求关键帧的情形 |
| 4. 候选运行不读正式章补缺，不改正式产物 | 通过 | `test_s07_candidate_isolation.py`；本次未写入 `output/` |
| 5. 契约、参考或图片变化后旧验收失效 | 通过，适用范围见第 5 节 | `test_spatial_qc_contract.py`：契约指纹、尺寸、本帧绑定空间的 `reference` 策略变化都能让真实写入的记录判为 `qc_stale`；修改无关空间的策略不影响本帧 |

## 5. 判据 5 的适用范围边界

- **启用空间字段的镜头**（带 `presence`、`support`、`frame_coverage`、`spatial_*` 等字段）：契约指纹包含本帧空间事实、本帧绑定空间的尺寸行、本帧绑定空间的参考策略。这三者任一变化，旧 QC 记录判为 `qc_stale`。
- **旧格式未迁移镜头**（无任何空间字段）：指纹保持原口径，不含尺寸行，也不含策略。因此改动这类镜头的 `scene_objects` 尺寸或空间策略，不会使其旧 QC 记录失效。这是为了避免引入功能时全部旧记录被误判，也避免写侧与读侧是否带上下文不同而误判。代价是这类镜头的尺寸变化不触发重验。迁移到空间字段后才受保护。
- 策略只取本帧实际绑定的空间。全章其他无关空间的改动不影响本帧。

## 6. 已知限制

- 修订入口 `apply_scoped_field_updates` 只允许修改已声明的叶子。若帧条目缺少某个可选字段（例如 `visibility_reason`），修订不能新建该字段。生成端需先声明字段，修订才能修改它。
- 计划的 `planned_frames` 按请求的帧集合推断首尾帧是否会生成。如果同一次运行中 `skip_first_frame` 生效，而首帧又不在磁盘上，计划与生成端会在此处不一致。目前生产路径中该组合未被验证，列为残余风险。
- 空间问句只来自镜头自身的空间字段，不包括尺寸判断。
- 修订授权为空间 code 增加了帧叶子与取景、转移、连续关系的授权。空间登记（`spatial_contract.spaces`）与参考策略不授权，仍由内容生产者修改。
- 第 4 至 6 镜候选不是完整的章级脚本。它只能用于隔离验收与评阅，不能直接采纳。

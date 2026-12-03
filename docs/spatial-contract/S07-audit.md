# S07：只读空间体检与隔离候选验收

范围：第 1、2 章正式脚本的只读检查；第 5 镜船头中近景的离线候选。零模型调用，未生图，未改正式产物。

## 1. 只读体检（正式章）

| 项 | 第 1 章 | 第 2 章 |
|---|---|---|
| `spatial_contract.version` | 缺失（旧格式） | 缺失（旧格式） |
| 镜头数 | 14 | 14 |
| `scene_objects` | 杨家别业小舟（船，4.5×1.3 米）、杨家马车（车，3.5×1.6 米） | 无 |
| 帧条目含 `presence` | 0 | 0 |
| 帧条目含 `support.id` | 59 | 46 |
| 空间 findings（v1 检查） | 0（未验证任何空间关系） | 0（未验证任何空间关系） |

结论：正式章没有空间登记。`support.id` 有 59 条，它们都引用未登记的空间实例（例如 `boat_demo_1`）。若日后直接启用契约而不登记这些空间，它们会全部被判为非法绑定（`spatial_ref_unknown`）。启用前需要先登记空间。

## 2. 第 5 镜候选（仅落候选，未采纳）

文件：`docs/spatial-contract/candidates/S07-shot5-candidate.json`，状态 `pending_review_not_adopted`。

- 范围：第 5 镜的 ff 与 lf 两帧。关键帧未编写；第 4、6 镜的连续性未核对（候选未声明 `spatial_continuity`）。
- 事实来源：正式章第 5 镜的文本与既有 `support.id`（`boat_demo_1`）。空间实例 `boat_demo_1` 关联 `scene_object` 「杨家别业小舟」，区域「船头」。
- 校验：仅含本镜的候选片段经 `spatial_contract_findings` 检查，结果为 0 条 finding。
- 尺寸锚点：候选上下文下，ff 与 lf 都注入「长4.5米、宽1.3米」。正式章此前由于文本未点名船，尺寸不会注入（见 `S01-trace.md`）。

采纳前需要人工评阅以下内容：区域命名、姿态与道具是否与原文一致，以及关键帧与前后镜的连续性。

## 3. 隔离规则验收

`tests/step02a_frame_gen/test_s07_candidate_isolation.py`（4 项）：
- 候选尺寸只来自候选规格，且测试中 `script_file` 与 `chapter_dir` 被替换为会报错的函数，证明没有读取正式章目录。
- 候选的空间实例缺少对应 `scene_object` 时，明确阻断，不回填。
- 带空间字段的镜头缺少空间上下文时，明确阻断，不回退。
- 不带空间字段的旧镜头仍按原口径降级。

## 4. 五条离线完成判据（原计划）

| 判据 | 结果 | 依据 |
|---|---|---|
| 1. 合法局部取景、遮挡、人物离场、时间跳跃可通过 | 通过 | `test_spatial_contract.py` 中的合法路径用例；`test_spatial_repair_authorization.py::test_legal_local_framing_revision_passes_replay` |
| 2. 有结构化证据的连戏矛盾被拒收，并指出角色、空间、帧位与字段 | 通过 | `test_collect_structured_issues_reports_spatial_finding_with_location`；`test_silently_removing_a_same_space_person_is_rejected_on_replay` |
| 3. 空间规格与参考进入实际发送请求，预检与实跑一致 | 通过 | 关键帧参考由 `keyframe_base_refs` 与 `assemble_keyframe_refs` 统一组装，执行计划与生成端共用；`test_plan_and_generation_send_the_same_keyframe_refs` 逐项比对计划列表与适配器实际收到的列表 |
| 4. 候选运行不读正式章补缺，不改正式产物 | 通过 | `test_s07_candidate_isolation.py`；本次未写入 `output/` |
| 5. 契约、参考或图片变化后旧验收失效 | 通过 | `test_spatial_qc_contract.py`：契约指纹变化；仅改载具宽度，经真实写侧 `write_sidecar` 写入的记录被真实读侧 `qc_state` 判为 `qc_stale`（正对照仍为 `qc_passed`）；上游首帧字节变化使尾帧参考摘要变化 |

判据 3 与判据 5 已在后续修订中闭合（见 4）。

## 5. 已知限制

- QC 指纹的尺寸行只对带空间字段的镜头生效。旧格式镜头的文本匹配尺寸不入指纹，因此改动旧镜头的 `scene_objects` 尺寸不会使其旧 QC 记录失效；这是为避免写侧与读侧是否带上下文不同而误判，代价是旧镜头的尺寸变化不触发重验。
- 空间问句只来自镜头自身的空间字段，不包括尺寸判断。
- 修订授权为空间 code 增加了帧叶子与取景、转移、连续关系的授权；空间登记（`spatial_contract.spaces`）与参考策略不授权，仍由内容生产者修改。

## 6. 候选范围说明

第 5 镜候选只用于 S07 离线隔离样本，不得采纳。它没有写 rame_coverage，也没有声明画外在场的角色（听香），因此不代表完整的第 5 镜空间事实。

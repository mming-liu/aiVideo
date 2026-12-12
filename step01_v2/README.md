# Step01 v2 Phase 0 / 1 空间切片

只读试验入口，基线 `543c35a`。本目录不接现有 Step01 默认入口，不写章产物、审计或提交清单，也不调用模型。输出只是给离线旧消费者检查的 v1 剧本片段，不是可上线的完整剧本。

## Phase 0：冻结材料与预期

| 冻结材料 | 身份 | 用途 |
| --- | --- | --- |
| 跨题材 A 原文 | SHA-256 `077f4e7e6e63f3c776eb6a67da1b140e2a24b4ef0491efaacc24efe309480fa2` | 既有室内试跑；`20261212T133834-22608` / `e650c41206e9` / BLOCK |
| 跨题材 B 原文 | SHA-256 `f38aad9bb345913d15958d520b8eb87a595d989eedceae7e9ba9eb60444b49e8` | 既有载具试跑；`20261212T133836-12020` / `de3bb6d8e796` / BLOCK |
| 正式第 1 章（只核身份） | `092bd92720a4b72c67f24262bfb118ac70bfaf84b8f37cce3a4c7493a356f063` | 继续保护的生产控制；不对它做迁移、覆盖或生成 |
| `tests/step01_v2/fixtures/area.json` | 本试验手写抽象对照 | 一个房间裁切到局部、切进另一房间、再返回；原房间人和道具状态保留，文件袋仅按明确事件换位/转换持有状态 |
| `tests/step01_v2/fixtures/vehicle.json` | 本试验手写抽象对照 | 载具全貌→尾部局部；第二镜驾驶员确定出画，但两帧仍绑定车辆资产和尺寸 |

A、B 自然稿不是 gold 正例；首轮只复现所选结构机制。先前已知的 `test_phase_c_handoff_closure.py::test_c1_step02a_records_recommendation_and_step02b_auto_adopts` 基线缺少 v4 成对证据，不在本阶段修改。

## Phase 1：可复现入口

```powershell
python -B -m step01_v2 tests/step01_v2/fixtures/area.json
python -B -m step01_v2 tests/step01_v2/fixtures/vehicle.json
python -B -m pytest -q -p no:cacheprovider tests/step01_v2 tests/shared/test_spatial_contract.py tests/step01_script_gen/test_world_state_replay.py tests/step02a_frame_gen/test_phase2_world_prompt.py
ruff check --no-cache step01_v2 tests/step01_v2
python -B tools/workspace_size_audit.py gates
```

CLI 成功只在 stdout 输出 JSON 片段；拒收时 stdout 为空、stderr 出一条带源路径的 JSON 诊断、退出码 2。纯函数 `replay_slice()` 可在投影前检查完整取景知识，`compile_slice()` 只承诺此处的 v1 可表达子集。

### 支持边界

- 输入 `step01.spatial-slice/1`。首轮每镜仅 `ff / lf`，单帧一个取景空间。稳定 ID 分别登记空间、人物、道具与资产。`initial` 指定各实体的已知起始事实；`move` 与 `set_prop` 事件在所选帧之前生效，同时刻同实体二次变更拒收。镜头切换不清空账本；不接受帧上另填位置/道具快照或以视觉散文改变世界。
- `regions_complete` 只用于 `partial`，默认 `false`。穷尽时补齐确定出画区域；未穷尽时，IR 内保留未列区域为 `unknown`。旧 `partial` 即使 `excluded_regions=[]` 仍隐式排除未列区域，见 `shared/spatial_contract.py:_outside_frame`。有「已知可见 + 仍未知」的开放局部范围时，旧 v1 会丢信息，拒收 `LEGACY_COVERAGE_UNREPRESENTABLE`；不硬填 `outside_frame`，也不降成整体 `unknown` 丢掉可见事实。缺乏跨空间视线证据时仍保留在场与位置，不假装已有出画证明。
- 测试独立断言两件事：① 只篡改投影 JSON，把确定可见的已放置道具删掉，实际 `replay_world_state()` 仍阻断；② 只省略 IR 的移动事件，先前已放置的道具不消失。另用 `build_step02a_spatial_context()` 和 `compose_frame_prompt()` 验证两类空间。车尾帧无可见驾驶员仍由 `frame_assets` 命中尺寸锚；删除此绑定的反证失去尺寸锚。
- 不实施第二阶段的发声窗口、模型作者、自由转场、闪回、跨章交接或真实媒体。这些不是首轮 PASS 的外推范围。已有门禁与旧默认入口保持原样。

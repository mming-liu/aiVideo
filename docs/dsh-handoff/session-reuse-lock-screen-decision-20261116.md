# 会话复用 / 锁屏约束下的执行路径裁定（2026-11-16）

> 本文件只记录裁定与状态，不改代码、不发真实调用、不提交、不触碰正式产物。

## 1. 用户问题

「能不能不新开会话区，直接模拟人为操作，复用原有会话区？」+ 补充约束「电脑会锁屏，基于这个来实施方案」。

## 2. 核实到的事实

| # | 事实 | 证据 |
|---|---|---|
| F1 | 两个原会话 62894610 / 378a4af4 均为 `standard` preset，cwd 均为 `C:\myFloders\git\aiVideo` | `~/.dsh/storages/session_projcache/sessions/*.json` 的 `agentPreset.val` |
| F2 | headless 无法接管 `standard` 会话（one-shot runner 不 compose preset） | `runs/probe_s2_20261116.err`：`session ... runs under agent preset "standard", which the one-shot runner does not compose` |
| F3 | 当前 WorkBuddy 会话没有任何桌面 GUI 控制工具，dsh 桌面应用此刻未运行 | 工具/Skill/Connector 核查：无 computer-use；进程表无 DeepSeek Harness 主窗口 |
| F4 | 续验上下文已全部落盘于冻结产物，三份 SHA 已核对吻合 | `step01-frozen-resume-verification-20261116.md` §2 |
| F5 | 续验已由当前会话等效执行到 `BLOCK`：2 次 HTTP 应答成功，第 3 次（修后终审）被 `cap 2` 拦下；正式三产物未替换、冻结稿未被污染 | 同上 §1/§2/§5 |

## 3. 裁定

- **「模拟人为操作复用原会话区」不成立**：F1+F2 封死后台接管，F3 封死 GUI 模拟，锁屏进一步使任何 GUI 路径不可依赖。
- **任务进度与会话解耦**：上下文在磁盘冻结产物（F4），续验已推进到门禁（F5）；是否锁屏、用哪个会话窗口都不改变这一状态。
- **真正的阻塞是门禁而非载体**：修后终审需第 3 次调用，预检上限 2 次（用户明令不得放宽）；确定性修复层改写入 111 处使 content_identity 变化，首轮审计不可复用。见 `step01-frozen-resume-verification-20261116.md` §3–§4。

## 4. 用户决策

在 §3 所述门禁下，用户选择 **「本轮到此为止」**：

- 保持终局 `BLOCK`，不批准追加第 3 次调用；
- 10 条 blocking（多为 `duplicate_injection` 等确定性门）与「首轮审计不可复用」缺口一并留到下一阶段重新规划；
- 不关闭确定性修复层、不做方案变更。

## 5. 收尾状态

- git HEAD `98d3edb`，工作树干净；本轮零代码改动、零真实调用、零提交。
- 正式三产物未替换（`step01_commit.json` SHA 仍 `15ea439a…8f6e7`，BLOCK 标记）；冻结候选 SHA 仍 `932af1af…00767`。
- 本文件为唯一新增留档。

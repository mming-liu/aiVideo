# 离线续干三项（2026-11-18）：M2.3 调度闭环 / M4 先修后审 / M2.4 resume 指针化

## 工作背景与硬约束

- 工作目录：`C:/myFloders/git/aiVideo`（aiVideo 工作区）。基线 HEAD `0ba3855`，工作树只有一份未跟踪留档。
- **本任务严格零真实模型调用**：不得发起任何 Step 01 文本生成/审计/修复、Step 02a 生图、Step 02b 真实视频生成、TTS 合成 POST。所有工作只走离线桩、`--dry-run`、单测与本地文件读写。运行前核对进程环境、命令行与 `.env.content` 叠加后的最终生效值；一旦某项验证必须真实调用才能完成，**停下报告**，不要自行发起或改判据。
- **不改正式门禁语义、不采纳正式产物**：`step01_commit.json`、accepted 成片、正式三产物一律不动；不改任何 blocking 判据或默认行为（默认开关保持现状）。若发现必须改门禁语义或放宽判据才能通过，停下报告。
- **保护工作树现有未跟踪文件**：`docs/dsh-handoff/session-reuse-lock-screen-decision-20261116.md` 是 WorkBuddy 主会话留档，**不要编辑、不要 add、不要提交**。提交时只 `git add` 本任务明确相关文件，绝不 `git add -A`。
- **保护并行改动**：不碰 awesome-seedance 及任何非本任务文件。修复与编辑必须可回退。
- **内容无关性**：新增/修改的检查、夹具与示例不得绑定具体作品/章节/人物；用匿名角色与通用道具，优先复用现有 `narrative_family_builder` 机制或内联匿名样本。
- Python：`C:/Users/ee54/AppData/Local/Python/pythoncore-3.14-64/python.exe`（全路径）。遇环境干扰加 `--basetemp=<临时目录> -p no:cacheprovider`，`PYTHONUTF8=1` 防乱码。
- 任务完成后写一份验收记录到 `docs/step01-layered-execution/offline-dispatch-verify-20261118.md`（入库），逐项列命令、退出码、读数与零调用证据。

---

## 已完成项（不要重复做，仅作现状背景）

盘查已确认以下均已落地，本任务**不得重写或重复下发**：
- CP1–CP4 阶段检查点**落盘**已接线（`shared/step01_checkpoint.py` + `main.py:3790/4093/11173`、`resume.py:411`）。`CP1_PLAN_VERIFIED`/`CP2_CANDIDATE_GENERATED`/`CP3_INITIAL_AUDIT_DONE`/`CP4_REPAIR_ROUND_K_DONE` 四态齐全，有 `read()`/`latest()`。
- M2.1 双层出站守卫 `shared/outbound_guard.py`（logical_calls/http_attempts/responses_received + 发前 fail-closed）已完成。
- M2.2 修后稿即刻落盘 + 成对额度预检已完成（`_persist_repair_round()`，main.py:11128）。
- M4 预审门 `pre_audit_gate()` / `assert_injection_idempotent()` 已完成（`step01_script_gen/commit_gate.py`），严格模式 `STEP01_PRE_AUDIT_GATE=1` 默认关闭，接入点 `main.py:2911–2927`（只拦截、返回 status=blocked / error=pre_audit_hard）。
- `run_hard_fix()` 已存在于 `step01_script_gen/constraints/engine.py:165`，且 v6.98 起**不再调 LLM**（`:288`）。它是确定性约束框架，不是待新建的模块。
- M-A2 双块恢复清单 `build_pending_manifest()`（`resume.py:173`）已完成，`--dry-run` 已能走 pending_candidate 分支。
- S02–S06、O1–O3、X5-03、V01、T01 各项近期交付均已完成（见对应 closeout 文档）。

---

## T1（M2.3）：调度闭环——超时落 PAUSED_AT_CPk + resume 从 checkpoint 续跑

### 现状与缺口
- CP1–CP4 **落盘**已有，但检查点模块**没有 PAUSED 态**（`shared/step01_checkpoint.py` 的 `STAGES` 只有四态，无 `PAUSED_AT_CPk`）。
- 全局闸仍在硬截断：`main.py:4241 / 8559 / 13772` 三处调 `_budget_exceeded()`（定义在 `:11626`，读 `STEP01_TOTAL_BUDGET_SEC` 默认 1200s），超时直接丢进度。
- `resume.py` 虽有 checkpoint 的 import/写入（`:411`），但**没有"读 latest checkpoint 决定续跑起点"**的消费逻辑：恢复仍靠显式 manifest，超时中断后不能从阶段边界续跑。

### 目标行为
1. 在 `shared/step01_checkpoint.py` 增加暂停态 `PAUSED_AT_CPk`（命名与现有四态风格一致，如 `PAUSED_AT_CP1_PLAN_VERIFIED` 或统一 `PAUSED_AT_CPk` + `stage` 字段，由执行端按最小改动定，写进验收记录）。提供配套的 `write_paused()`/`read_paused()`（若复用 `write()` 需保证不污染四态 `latest()` 的正常语义）。
2. 超时不再裸丢进度：`_budget_exceeded()` 或等效的单阶段 SLA 触发时，把当前已完成的最新 CP 记为 PAUSED 态（含 `stage`、run_id、revision、时间戳），再返回 BLOCK/超时结论。默认 `STEP01_TOTAL_BUDGET_SEC` 行为不变（仍可用 0=不限时），不得擅自放宽上限。
3. `resume.py` 增加消费端：当检测到 PAUSED 态且存在合法 manifest/快照时，能据 checkpoint 的 `stage` 给出续跑起点（打印可读决策，如 `RESUME_FROM_CP3`），仍走既有 `_reusable_final_audit` / pending_candidate 判据，不跳过任何审计身份校验。
4. **默认行为不变**：不设 PAUSED 相关环境变量时，入口行为与改造前逐字一致；新逻辑只在显式启用或以 PAUSED 态恢复时生效。

### 责任文件
- `shared/step01_checkpoint.py`（新增暂停态与读写接口）
- `step01_script_gen/main.py`（超时分支落 PAUSED；改动局限于 `_budget_exceeded` 相关调用点，不动门禁判据）
- `step01_script_gen/resume.py`（消费 PAUSED 态决定续跑起点）
- 新增测试：`tests/shared/test_step01_checkpoint_paused.py`、`tests/step01_script_gen/test_resume_from_checkpoint.py`

### 验收
- `python -m pytest tests/shared/test_step01_checkpoint_paused.py tests/step01_script_gen/test_resume_from_checkpoint.py tests/step01_script_gen/test_resume_run_pending.py -q` 全绿。
- 覆盖：PAUSED 写入后 `latest()` 正常四态语义不被污染；超时→PAUSED 落盘字段完整；resume 读 PAUSED 给出正确 `RESUME_FROM_CPx`；无 PAUSED 时默认路径不变；非法/损坏 checkpoint 的 fail-closed。
- 零调用证据：全部桩/临时目录，日志无 provider POST，`model_sends`/`network_calls` 类计数为 0。
- 临时产物只落隔离根，正式章节 snapshots 只读或复制到隔离根后操作，不写正式产物。

---

## T2（M4）：先修后审——确定性 hard 的局部自愈三态

### 现状与缺口
- 预审门 `pre_audit_gate()`（`commit_gate.py:45`）现状：发现 hard 直接返回 `status=blocked / error=pre_audit_hard`（`main.py:2911–2927`），**只拦截、不修复**。
- `run_hard_fix()` 已存在（`constraints/engine.py:165`）且不调 LLM（`:288`），具备对 script 做确定性修复的能力，返回 `(script, RepairReport)`（`return_report=True`）。
- 缺口：把"预审门发现 hard → 先经确定性修复 → 再判定是否仍需拦截/交修复轮"串起来，并按三态区分。

### 目标行为
1. 新增纯确定性函数（建议落在 `step01_script_gen/commit_gate.py` 或 `constraints/engine.py`，由执行端按依赖关系定，写进验收记录），在 strict 模式下对 `pre_audit_gate()` 的 hard findings 调**已有** `run_hard_fix()` 做局部修复（不得新建第二个修复实现，不得调 LLM）。
2. 修复后重跑 `pre_audit_gate()`，输出**三态**结论（对齐 MA 复核要求）：
   - `healed`：确定性 hard 已全部消除，给出修复后 script（供后续流程消费，但**不自动采纳为正式产物**）；
   - `needs_llm_repair`：仍有 hard 且属需文本重生成的类型，交既有修复轮路径，不自行放宽；
   - `unresolved`：无法判定/修复失败，保持 blocked 原语义并给出可读原因。
3. **默认关闭**：严格模式仍由 `STEP01_PRE_AUDIT_GATE=1` 开启，未开启时入口行为逐字不变。`healed` 态是否自动替换送审 script 由调用方显式决定，函数本身只返回建议，不写盘、不采纳。
4. 不破坏既有 `assert_injection_idempotent()` 的 `duplicate_injection` 硬拒绝语义。

### 责任文件
- `step01_script_gen/commit_gate.py`（三态函数与返回契约）
- `step01_script_gen/main.py`（`_run_final_semantic_audit()` 预审门分支接入三态；仅 strict 模式路径）
- 测试：`tests/step01_script_gen/test_commit_gate_pre_audit.py` 扩展"局部自愈三态"

### 验收
- `python -m pytest tests/step01_script_gen/test_commit_gate_pre_audit.py tests/step01_script_gen/constraints -q` 全绿（原 5 条保持通过，新增 healed / needs_llm_repair / unresolved 三态各至少 1 条）。
- 断言：healed 态 hard 数归零且不调 LLM（可用 monkeypatch 断言 provider 未被触碰）；needs_llm_repair 保持 blocked 且不吞 hard；unresolved 给出可读原因；默认关闭时入口行为不变；duplicate_injection 仍被 `assert_injection_idempotent` 拒绝。
- 零调用证据：全程桩 script 与本地临时目录，无 provider POST。

---

## T3（M2.4）：resume 自动消费修复轮指针的 requires_fresh_audit 态

### 现状与缺口
- `_persist_repair_round()`（`main.py:11128`）已原子写 `snapshots/_repair_round_pointer.json`，内含 `requires_fresh_audit=True`、`revision`、`audit_revision`、`path`，并写 M-A2 双块清单（`build_pending_manifest()`）。
- 缺口：`resume.py` 目前走 pending_candidate 需要**显式 manifest**（`step01_resume.json`），还没有"自动读 `_repair_round_pointer.json` 的合法态作为 pending 候选"的入口。指针写了但 resume 不主动消费，恢复仍依赖人记得传哪个 manifest。

### 目标行为
1. 在 `resume.py` 增加从章节目录**自动发现** `_repair_round_pointer.json` 的逻辑：当显式 manifest 缺失，但指针指向的快照存在、`requires_fresh_audit=True`、且快照 revision 与盘上审计 `input_revision` 不同（合法的重审场景）时，构造等效的 pending 恢复决策。
2. 输出与现有 `PENDING_CANDIDATE_REAUDIT` 一致的决策与 `next_action`，复用既有身份校验（原文 SHA、冻结计划、审计身份），**不得跳过** `_reusable_final_audit` 的判据或把同 revision 的稿误当需重审。
3. 非法/缺失/损坏指针 → fail-closed，给出可读原因，绝不猜路径或伪造候选。默认不改变显式 manifest 路径的既有行为。

### 责任文件
- `step01_script_gen/resume.py`（自动发现指针 + 构造 pending 决策）
- 测试：`tests/step01_script_gen/test_resume_run_pending.py` 扩展或新增 `test_resume_auto_pointer.py`

### 验收
- `python -m pytest tests/step01_script_gen/test_resume_run_pending.py tests/step01_script_gen/test_resume_auto_pointer.py -q` 全绿。
- 覆盖：合法指针→自动得到 pending 决策；无指针→走原路径；损坏指针→fail-closed；同 revision 稿不被误判需重审；`--dry-run` 下零写正式产物、零调用。
- 零调用证据：`--dry-run`，日志无 provider POST。

---

## 完成判据与提交

- 三项全部通过各自验收命令，合并回归：`python -m pytest tests/shared/test_step01_checkpoint_paused.py tests/step01_script_gen/test_resume_from_checkpoint.py tests/step01_script_gen/test_commit_gate_pre_audit.py tests/step01_script_gen/test_resume_run_pending.py -q` 全绿。
- 零真实模型调用、未改门禁 blocking 判据、未改默认行为、未采纳正式产物、未触碰未跟踪留档。
- 验收记录写入 `docs/step01-layered-execution/offline-dispatch-verify-20261118.md`。
- 提交时只 `git add` 本任务相关文件；按已授权范围可自行提交并 push 双远端（Gitee `origin` / GitHub `github`），提交后核对双远端 HEAD 一致。
- 若任何子项发现必须真实调用、必须改门禁语义或涉及产品取舍，**停下报告**，不要自行决定。

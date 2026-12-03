# 交付报告（S01–S09 本轮终局）

交付时间：2026-12-04（+08:00）
分支/工作树：`feat/qc-v2-architecture`，改动**未提交**，与并行修改共存。

## 一、五个终点

| 终点 | 状态 | 交付物 |
|---|---|---|
| 代码落盘 | 完成 | 35 改 + 7 新增（+2122/−84）；S02–S06 实现、迁移说明见 `README.md` §二–§三，模块状态见 §五 |
| 离线验收 | 完成 | `evidence-index.md`；受影响全量 `6357 passed, 187 skipped, 1 xfailed`；ruff/hygiene/卫生测试/diff-check 全过 |
| 真实生成收益 | **部分**（2 次真实 Step01 轻量计划，上限 3） | `evidence/step01_real_outline{,_b}.json`：两次模型都产出 `voice_delivery` 并写成 `plan["speech"]`；整份计划均被既有承载契约拒绝（与发声无关）。**未**运行完整 Step01/Step02/真实 TTS |
| Lip-Sync 结论 | `not_run` | `S08-lipsync-not-run.md`；S09 不接入（`S09-decision.md`） |
| 正式采纳 | 未发生 | 候选只在隔离目录评阅，未覆盖正式稿；保护清单前后一致（`evidence-index.md` §7） |

## 二、实际解决的三类问题

1. **剧本冲突（同人占嘴与对白重叠）**：`shared/speech_execution.py` 把 `voice_delivery`
   与 `mouth_blocks` 变成结构事实；Step01 终稿门（`main._speech_gate` → `orchestrator/persist.py`
   诊断）与 Step02b `--plan-only` 在付费生成前阻断，报告定位到角色、声音引用与重叠区间。
   现场候选实测：第 5 镜「3–6 s 饮酒 + 全程开口」被判 `speech_mouth_conflict`（`[3,6)`）。
2. **生成遗漏（请求没安排说话人/区间/听者）**：计划声明逐声音语义；脚本出声镜头必须带
   `speech.windows`（缺 ⇒ `speech_window_missing`）；最终视频提示在压缩后追加不可截断的
   `【发声执行】` 块（说话人、区间、先后顺序、占嘴约束），请求身份纳入逐镜发声摘要。
3. **视听错位**：`SpeechUnit` 携带语义与镜头局部窗口；真实音频回验只认「实测 + 边车身份
   核验」；时间线/字幕/渲染音频同一来源，播放起点=窗口起点；`gentle_atempo` 只应用一次；
   超窗返回生产者（`SpeechWindowOverflow`），不截音、不自动加速。

## 三、明确未做/未证

- 完整 Step01 真实稿、真实 TTS、Step02a/02b 付费生成：`not_run`（授权/成本/请求上限）。
- 真实视频里嘴部是否按提示运动：`not_measured`；不宣称同步。
- Lip-Sync：`not_run`（素材对照不全、权重/GPU/授权未具备）。
- 一镜多发声窗口（同一声音拆两个窗口）：当前单镜单 TTS 轨无法表达——**复核后已改为
  显式阻断**（`tts_mix` 下抛 `RenderError(speech_window_binding_ambiguous)`），不再
  「告警后按整镜播放」；多窗口拆轨仍未实现。
- 旁白轨自动挂 `inner_monologue_light`：时间线/后端支持，main 只对白心声自动挂。
- 正式采纳/覆盖/发布：未发生。

## 四、复现入口

```powershell
# 契约与投影
python -m pytest tests/shared/test_speech_execution.py -q
# S03 生成门
python -m pytest tests/step01_script_gen/test_speech_execution_gate.py -q
# S04 请求侧
python -m pytest tests/step02b_video_gen/test_speech_request.py -q
# S05/S06 音频与效果
python -m pytest tests/step04_merge/test_speech_window_timeline.py tests/step04_merge/test_speech_effect.py -q
# 现场回放（零模型调用）
python tools/voice_unit_report.py --chapter-dir output/锦衣夜行/part_01_杀青州/chapter_001 `
  --plan-from-script --speech-only --out-json docs/speech-delivery/evidence/legacy_formal.speech.json
# 门禁
python tools/ruff_gate.py; python tools/workspace_size_audit.py --check-hygiene
```

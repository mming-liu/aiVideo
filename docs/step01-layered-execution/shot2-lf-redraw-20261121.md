# shot2 尾帧重抽执行记录（2026-11-21）

## 结论

**未通过验收，暂停交付，未提交/未推送。** 真实生成成功且仅 1 次 POST，双副本像素一致、预算 33→34；但新帧的既有 QC sidecar 状态为 **`qc_rejected`**（2 条 warning），不满足任务书「新帧 QC 通过 / 状态 passed」的成功判据。已按边界停止，未手工改写 QC 状态、未改门禁判据、未追加图片 POST。

## 执行命令与结果

### S1 零调用门禁重签

演练：

```bash
python tools/production_context.py --receipt "output/锦衣夜行/part_01_杀青州/chapter_001/step01_adoption.json" --refresh-gate --print-refresh
```

- `status=PASS`、`blocking=false`、`blocking_count=0`
- `rule_source_fingerprint=81a6566874e99b99`
- `gate_refresh.model_sends=0`

正式落盘：

```bash
python tools/production_context.py --receipt "output/锦衣夜行/part_01_杀青州/chapter_001/step01_adoption.json" --refresh-gate
```

- 写出四份：`step01_quality.json` / `step01_audit.json` / `step01_commit.json` / `step01_adoption.json`
- `ok=true`，`commit_status=COMMITTED`，`blocking_count=0`，`audit_status=ok`
- `from_fingerprint=8050857f18c1877f` → `to_fingerprint=81a6566874e99b99`
- `model_sends=0`
- 脚本 SHA-1 仍为 `17719bd87fe93c4dbe1bfed525358da2177dda14`

### S2 plan-only

```bash
python step02a_frame_gen/main.py --shots 2 --frames lf --plan-only
```

- `shots=[2]`，`frames_requested=["lf"]`
- `shot_frames=[{"shot":2,"lf":"generate"}]`
- `totals.images_total=1`
- `writes` 中唯一的帧图是
  `.../vimax_working/shots/2/last_frame.png`；其余为哈希/描述/注册表/质量日志等共享记账文件
- 参考资产 `to_generate` 全为 0（肖像、场景、道具均复用）
- `image_budget: used=33, pending=0, remaining=139`
- 无 shot2 LF 以外的 `generate` 项

> 注：plan-only 的 `visual_plan.model` 显示为 `volcengine:agnes-image-2.1-flash`，这是
> `step02a_frame_gen/execution_plan.py::_image_model()` 先取 `AGNES_IMAGE_MODEL` 的
> 展示层缺陷；实际 provider/model 以 `_image_gen/config.py` + `shared/config.py` 为准，
> 真实请求日志为 `doubao-seedream-5-0-lite-260128`。

### S3 真实生成

```bash
python step02a_frame_gen/main.py --shots 2 --frames lf
```

进程内额外设置（仅收紧重试，不改变模型）：

```text
QC_MAX_ATTEMPTS=2
VOLCENGINE_IMAGE_MAX_ATTEMPTS=2
VOLCENGINE_IMAGE_MAX_POSTS=2
```

- 运行前身份重验通过（`require_semantic_gate` + `verify_step01_commit_manifest`），
  未出现 `QualityGateError`
- 真实 POST：**1 次**（`step02_events.jsonl` 1 条 `request_sent`；`step02a.log`
  新增 1 条 `image_submit: model=...`、1 条 `image_submit response`、1 条
  `[OK] 尾帧已保存`，无重试、无 repair）
- 请求模型：`doubao-seedream-5-0-lite-260128`，`size=1440x2560`，`refs=3`
- 服务端响应 `"model":"doubao-seedream-5-0-260128"`；历史日志中所有 lite 请求
  的响应均为此值，属服务端 canonical model 回显，不是模型切换
- 实际落盘：`images/shot_2_lf.png`（469,903 B，15:07:41）
- 未请求首帧、未请求 shot1；`vimax_working/shots/2/.lock_frame_first_frame`
  仍在（2026-11-15 09:45:15，未改动）

## 验收读数

| 项目 | 结果 |
|---|---|
| 真实 POST | 1（shot2 LF） |
| 预算账 | `used=34`、`limit=172`、`pending=0`；`outcomes.generated_ok=34`，其余 0 |
| 产品验收 | `step02a_quality.json`：`status=PASS`、`blocking=false`、`missing=[]` |
| 双副本像素 | `1440x2560` vs `1440x2560`，`max_abs_diff=0`，`diff_pixels=0/3686400` |
| 权威帧 SHA-1 | `dfb92d948931b2acf0aeb26de553bde41dea12b3` |
| images 副本 SHA-1 | `d96dcd5736cc52686809fd7f7beeec9f6607d312`（PNG 编码不同，像素相同） |
| 新帧 SHA-256 | `75f204e9e2a7af7decd2611774a8a1c010753c73a6343f7652f588cfc4ea720f` |
| QC sidecar | **`qc_rejected`**，`has_hallucination=true`，2 条 warning，无 critical |

### QC 详情

`vimax_working/shots/2/last_frame_hallucination.json`：

```json
{
  "status": "qc_rejected",
  "has_hallucination": true,
  "issues": [
    {
      "category": "action_mismatch",
      "severity": "warning",
      "description": "图中人物动作「站」(standing) 未出现在描述中（Light green robe, hair orn）"
    },
    {
      "category": "unexpected_object",
      "severity": "warning",
      "description": "[opencode] 检测到潜在视觉问题（解析失败，关键词匹配）"
    }
  ]
}
```

- 8 条锚点二值问答全部为 `yes`（杨旭画中偏左、听香画右、各自承载面、
  双向视线、竹箫/油纸伞持物），人数 `person_count=2`
- 第一条 warning 是确定性动作对账：图中检测到「站」，而本帧 prompt 未写「站立」；
  第二条是 QC 响应 JSON 解析失败后的关键词兜底 warning
- 既有判定 `has_hallucination = has_critical or warn_n >= 2`，因此 2 条 warning
  被判为 `qc_rejected`；但生成桥仅在 `critical` 时删帧重抽，故本帧被保留
- 按「至多 1 次重试」边界，对同一张图额外做了一次 QC 复核（不改图、不改阈值、
  不改 provider/prompt，仅绕过 settled-sidecar 缓存守卫）；结果仍为同样 2 条 warning、
  `qc_rejected`。未再重试
- 复核前证据备份：`.tmp/qc_before_retry/`

## 未触碰 / 未做

- 未生成 shot2 以外任何帧；未生成 shot3 FF；未补 21 张从未生成帧
- 未生成/刷新参考资产
- 未触碰 shot1 FF/LF、shot2 FF；未删除任何 `.lock_frame_*`
- 未进 step02b；未做视频生成
- 未改 step01 脚本内容、未改门禁判据语义
- 未提交、未推送（成功判据第 3 项未满足，不写成功提交）

## 需要裁决的下一步

1. **接受该帧**：2 条 warning 均非 critical，锚点问答全对；若接受，需要确认是否
   把 QC sidecar 视为可接受（不建议手工改状态下结论），并确认预算账按
   `generated_ok=34` 还是改判 `qc_rejected=1`。
2. **再抽一次**：需授权第 2 次图片 POST（预算 34→35），并在 shot2 `lf_desc`
   中补「听香站立」以消除确定性 warning；这会改脚本字节/revision，需要重新
   重签门禁。
3. **调整 QC**：例如换 QC provider、模型或阈值；这会改判定语义，不建议在未裁决前做。

在裁决前，当前权威帧与 `images/shot_2_lf.png` 保留本次生成结果，供直接查看；
门禁四件套已零调用重签到当前指纹，可支撑后续合法入口。

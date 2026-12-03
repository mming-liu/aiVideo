"""`shared/image_qc.py` 的结构拆分件（Q04）；对外符号仍从父模块导入.

- contract_and_sidecar：契约/指纹/请求快照/身份/状态机/sidecar；
- vlm_client：OpenCode Go 视觉通道、会话与重试、grounding 检测；
- prompting：QC 提示词构建、判定解析、语义 QC 入口；
- legacy_rules：人数/复制/动作对账、claim 检查、修复计划与 targeted questions；
- deterministic_probes：bbox 几何与局部修复选区（零模型纯函数）；
- compare_v2：`QC_IMAGE_MODE=compare_v2` 单次多图并排对比质检（画布/严格 JSON/入口）；
- _facade：parts 对父模块可打桩符号的调用时动态解析（monkeypatch 兼容）。
"""

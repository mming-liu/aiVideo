# -*- coding: utf-8 -*-
"""R4.5-B 离线行为等价验收：公共整稿请求/解析核心、GAP 退化判定与超限重生成.

受控脚本/假服务，零真实模型调用；不依赖 `.tmp` 或正式 output。
"""
from __future__ import annotations

import copy
import json
from types import SimpleNamespace

import pytest

from _text_gen.deepseek_schema import SCRIPT_SCHEMA
from step01_script_gen.orchestrator import runtime as rt

pytestmark = pytest.mark.v2_request


class _RecLogger:
    def __init__(self):
        self.records = []
        self.console_silent = False

    def _write(self, level, *args, **kwargs):
        self.records.append((level, " ".join(str(x) for x in args)))

    def separator(self, *a, **kw):
        self._write("separator", *a)

    def info(self, *a, **kw):
        self._write("info", *a)

    def warn(self, *a, **kw):
        self._write("warn", *a)

    def warning(self, *a, **kw):
        self._write("warn", *a)

    def error(self, *a, **kw):
        self._write("error", *a)

    def debug(self, *a, **kw):
        self._write("debug", *a)

    def __getattr__(self, name):
        def _noop(*a, **kw):
            return None
        return _noop


def _warns(log):
    return [msg for level, msg in log.records if level == "warn"]


# ---------------------------------------------------------------------------
# 时长/结构超限重生成共用的 _generate_and_parse_script()
# ---------------------------------------------------------------------------


def _wire_runtime(monkeypatch, *, generate, text="", error="", parse=None):
    reqs, metrics, log = [], [], _RecLogger()
    monkeypatch.setattr(rt, "_metrics_inc", lambda key: metrics.append(key))
    monkeypatch.setattr(rt, "_logger", log)

    def _create_service():
        class _Svc:
            def generate(self, req):
                reqs.append(req)
                return generate(req)
        return _Svc()

    monkeypatch.setattr(rt, "create_service", _create_service)
    parse_calls = []

    def _parse(raw, **kwargs):
        parse_calls.append((raw, kwargs))
        if parse is not None:
            return parse(raw, **kwargs)
        return {"shots": [{"index": 1}]}

    monkeypatch.setattr(rt, "parse_response", _parse)
    return SimpleNamespace(reqs=reqs, metrics=metrics, log=log, parse_calls=parse_calls)


@pytest.mark.parametrize(("metric_key", "warn_label"), [
    ("calls.regen_over_limit", "收敛"),
    ("calls.regen_structural", "结构收敛"),
])
def test_r45b_runtime_success_uses_common_core_and_keeps_default_temperature(
        monkeypatch, metric_key, warn_label):
    result = SimpleNamespace(success=True, text=" ```json\n{\"shots\":[1]}\n``` ", error="")
    state = _wire_runtime(monkeypatch, generate=lambda req: result)
    script = rt._generate_and_parse_script(
        system_prompt="SYS", user_prompt="USER", metric_key=metric_key,
        warn_label=warn_label, novel_text="原文", plan={"plan_id": "p"},
        model="model-x", timeout_sec=12.5)
    assert script == {"shots": [{"index": 1}]}
    assert state.metrics == [metric_key]
    assert len(state.reqs) == 1
    req = state.reqs[0]
    assert req.system_prompt == "SYS" and req.user_prompt == "USER"
    assert req.json_schema is SCRIPT_SCHEMA
    assert req.model == "model-x" and req.timeout_sec == 12.5
    assert req.temperature == 0.05          # 省略参数 ⇒ TextGenerationRequest 原默认值
    assert len(state.parse_calls) == 1
    assert state.parse_calls[0][0].strip() == '{"shots":[1]}'
    assert state.parse_calls[0][1] == {
        "novel_text": "原文", "plan": {"plan_id": "p"}}
    assert _warns(state.log) == []


def test_r45b_runtime_generation_exception_degrades_to_none(monkeypatch):
    def _boom(req):
        raise RuntimeError("network down")

    state = _wire_runtime(monkeypatch, generate=_boom)
    assert rt._generate_and_parse_script(
        system_prompt="S", user_prompt="U", metric_key="calls.regen_over_limit",
        warn_label="收敛", novel_text="原文", plan=None) is None
    assert state.metrics == ["calls.regen_over_limit"]
    assert len(state.reqs) == 1
    assert state.parse_calls == []
    assert _warns(state.log) == ["[WARN] 收敛重生成失败: network down，保留原版"]


def test_r45b_runtime_result_failure_and_parse_failure_and_empty_shots(monkeypatch):
    failed = SimpleNamespace(success=False, text="ignored", error="provider cut")
    state = _wire_runtime(monkeypatch, generate=lambda req: failed)
    assert rt._generate_and_parse_script(
        system_prompt="S", user_prompt="U", metric_key="calls.regen_structural",
        warn_label="结构收敛", novel_text="原文", plan=None) is None
    assert state.parse_calls == []
    assert _warns(state.log) == ["[WARN] 结构收敛重生成失败: provider cut，保留原版"]

    ok = SimpleNamespace(success=True, text="not-json", error="")
    state = _wire_runtime(
        monkeypatch, generate=lambda req: ok,
        parse=lambda raw, **kw: (_ for _ in ()).throw(ValueError("bad json")))
    assert rt._generate_and_parse_script(
        system_prompt="S", user_prompt="U", metric_key="calls.regen_over_limit",
        warn_label="收敛", novel_text="原文", plan=None) is None
    assert _warns(state.log) == ["[WARN] 收敛 JSON 解析失败，保留原版: bad json"]

    state = _wire_runtime(
        monkeypatch, generate=lambda req: ok, parse=lambda raw, **kw: {"shots": []})
    assert rt._generate_and_parse_script(
        system_prompt="S", user_prompt="U", metric_key="calls.regen_structural",
        warn_label="结构收敛", novel_text="原文", plan=None) is None
    assert _warns(state.log) == ["[WARN] 结构收敛返回空 shots，保留原版"]


def test_r45b_runtime_constructor_exception_still_propagates(monkeypatch):
    state = _wire_runtime(monkeypatch, generate=lambda req: None)
    monkeypatch.setattr(rt, "create_service",
                        lambda: (_ for _ in ()).throw(RuntimeError("constructor boom")))
    with pytest.raises(RuntimeError, match="constructor boom"):
        rt._generate_and_parse_script(
            system_prompt="S", user_prompt="U", metric_key="calls.regen_over_limit",
            warn_label="收敛", novel_text="原文", plan=None)
    assert state.metrics == ["calls.regen_over_limit"]


# ---------------------------------------------------------------------------
# main() GAP 重生成：公共核心 + 单次退化判定
# ---------------------------------------------------------------------------


def _gap_harness(tmp_path, monkeypatch, *, handler, prev_climax, new_climax,
                 parse_fn=None, reason_fn=None, regen_script=None):
    from test_r3_orchestration_equivalence import _sample_script, _setup_main_env

    m, _ch_dir, _script_file = _setup_main_env(tmp_path, monkeypatch)
    monkeypatch.setattr(m._mrt, "_prompt_changed", lambda *a, **kw: True)
    monkeypatch.setattr(m._mrt, "GAP_ANALYSIS_ENABLED", True)
    monkeypatch.setattr(m._mrt, "GAP_MAX_REGEN_ATTEMPTS", 2)
    initial = _sample_script("初稿", rev="rev_init")
    regen = regen_script or _sample_script("重生稿", rev="rev_regen")
    monkeypatch.setattr(
        m._mgn, "_generate_script_candidates",
        lambda *a, **kw: [({"total": 96, "detail": "ok", "_model": "m1"},
                           copy.deepcopy(initial))])
    state = SimpleNamespace(
        requests=[], metrics=[], gap_prompts=[], logs=_RecLogger(),
        consoles=[], commits=[], parse_calls=[], reason_calls=[],
        is_retry_degraded_calls=0,
    )

    def _validate(script, _novel):
        if script.get("title") == "重生稿":
            return {"overall_pass": True, "distribution": {"climax_shots": new_climax}}
        return {"overall_pass": False, "low_coverage_shots": [{"index": 1}],
                "distribution": {"climax_shots": prev_climax}}

    monkeypatch.setattr(m._mrt, "validate_script_gap", _validate)
    monkeypatch.setattr(m._mrt, "gap_needs_full_regen",
                        lambda validation: not validation.get("overall_pass"))
    monkeypatch.setattr(m._mrt, "print_gap_report", lambda *a, **kw: None)
    monkeypatch.setattr("step01_script_gen.gap_analysis.build_gap_report",
                        lambda *a, **kw: {})
    monkeypatch.setattr(m._mrt, "_load_gap_analysis_context",
                        lambda validation: "gap-context")
    monkeypatch.setattr(m._mrt, "_build_regen_iron_rules", lambda: "iron-rules")
    monkeypatch.setattr(m._mrt, "build_regen_feedback", lambda *a, **kw: "")
    monkeypatch.setattr(m._mrg, "_build_gap_regen_prompt",
                        lambda *a, **kw: (state.gap_prompts.append(a) or
                                         ("GAP-USER", "GAP-SYSTEM")))
    monkeypatch.setattr(m._mrt, "_full_script_timeout_sec", lambda: 321.0)
    monkeypatch.setattr(m._mrt, "_logger", state.logs)
    monkeypatch.setattr(m._mrt, "_console", lambda msg: state.consoles.append(msg))
    monkeypatch.setattr(m._mrt, "_metrics_inc",
                        lambda key: state.metrics.append(key))

    def _create_service():
        class _Svc:
            def generate(self, req):
                state.requests.append(req)
                return handler(req)
        return _Svc()

    monkeypatch.setenv("STEP01_ENGINE", "v1")
    monkeypatch.setattr(m._mrt, "create_service", _create_service)
    _real_parse = m._mrt.parse_response

    def _parse(raw, **kwargs):
        state.parse_calls.append((raw, kwargs))
        if parse_fn is not None:
            return parse_fn(raw, **kwargs)
        return _real_parse(raw, **kwargs)

    monkeypatch.setattr(m._mrt, "parse_response", _parse)

    def _reason(prev, new, novel, *, climax_rescue=False):
        state.reason_calls.append((prev.get("title"), new.get("title"), novel,
                                   climax_rescue))
        if reason_fn is None:
            return None
        return reason_fn(prev, new, novel, climax_rescue=climax_rescue)

    monkeypatch.setattr(m._msc, "_retry_degrade_reason", _reason)

    def _is_degraded(*a, **kw):
        state.is_retry_degraded_calls += 1
        raise AssertionError("main GAP 不应再调用 _is_retry_degraded")

    monkeypatch.setattr(m._msc, "_is_retry_degraded", _is_degraded)
    monkeypatch.setattr(m._mrg, "_bind_regen_plan_identity", lambda *a, **kw: [])
    monkeypatch.setattr(m._mrg, "_regen_world_state_problem", lambda *a, **kw: None)

    def _commit(script, novel, **kwargs):
        state.commits.append((copy.deepcopy(script), kwargs))
        return copy.deepcopy(script), {"status": "COMMITTED",
                                       "quality": {"status": "PASS"}}

    monkeypatch.setattr(m._mcm, "_commit_step01_outputs", _commit)
    state.module = m
    return state


def _ok_handler(text):
    return lambda req: SimpleNamespace(success=True, text=text, error="")


def test_r45b_gap_normal_parse_passes_temperature_and_adopts(tmp_path, monkeypatch):
    from test_r3_orchestration_equivalence import _sample_script

    regen = _sample_script("重生稿", rev="rev_regen")
    text = "```json\n" + json.dumps(regen, ensure_ascii=False) + "\n```"
    state = _gap_harness(tmp_path, monkeypatch, handler=_ok_handler(text),
                         prev_climax=2, new_climax=3)
    assert state.module.main() == 0
    assert len(state.requests) == 1
    req = state.requests[0]
    assert req.system_prompt == "GAP-SYSTEM" and req.user_prompt == "GAP-USER"
    assert req.temperature == 0.2
    assert req.json_schema is SCRIPT_SCHEMA and req.timeout_sec == 321.0
    assert req.model is None
    assert state.metrics == ["calls.gap_regen"]
    assert len(state.parse_calls) == 1
    assert state.parse_calls[0][0].startswith('{"title": "重生稿"')
    assert "```" not in state.parse_calls[0][0]
    assert state.reason_calls == [("初稿", "重生稿", "甲在客栈。", False)]
    assert state.is_retry_degraded_calls == 0
    assert state.commits[-1][0]["title"] == "重生稿"
    assert not any("GAP 重生成失败" in msg or "重试版质量退化" in msg
                   for msg in _warns(state.logs))


def test_r45b_gap_result_failure_soft_degrades_to_original(tmp_path, monkeypatch):
    state = _gap_harness(
        tmp_path, monkeypatch, prev_climax=2, new_climax=3,
        handler=lambda req: SimpleNamespace(
            success=False, text='{"shots": [{"index": 1}]}', error="upstream cut"),
        parse_fn=lambda raw, **kw: (_ for _ in ()).throw(
            AssertionError("success=False 不应解析")))
    assert state.module.main() == 0
    assert len(state.requests) == 1
    assert state.metrics == ["calls.gap_regen"]
    assert state.commits[-1][0]["title"] == "初稿"
    assert state.reason_calls == []
    assert "[WARN] GAP 重生成失败，保留上一版: upstream cut" in _warns(state.logs)
    assert any("重生成失败（详见 step01.log），保留上一版" in x
               for x in state.consoles)


def test_r45b_gap_empty_shots_still_reach_downstream_degrade(tmp_path, monkeypatch):
    """公共核心不替 GAP 拦截空 shots；仍交下游退化判定决定回退."""
    state = _gap_harness(
        tmp_path, monkeypatch, prev_climax=2, new_climax=3,
        handler=_ok_handler('{"title": "重生稿", "shots": []}'),
        parse_fn=lambda raw, **kw: {"title": "重生稿", "shots": []},
        reason_fn=lambda *a, **kw: "下游判定：空 shots")
    assert state.module.main() == 0
    assert len(state.requests) == 1
    assert len(state.parse_calls) == 1
    assert state.reason_calls == [("初稿", "重生稿", "甲在客栈。", False)]
    assert state.commits[-1][0]["title"] == "初稿"
    assert "[GAP] 重试版质量退化：下游判定：空 shots，回退保留上一版" in _warns(state.logs)


def test_r45b_gap_json_parse_failure_soft_degrades_to_original(tmp_path, monkeypatch):
    state = _gap_harness(
        tmp_path, monkeypatch, prev_climax=2, new_climax=3,
        handler=_ok_handler("not valid json"),
        parse_fn=lambda raw, **kw: (_ for _ in ()).throw(ValueError("bad json")))
    assert state.module.main() == 0
    assert len(state.parse_calls) == 1
    assert state.commits[-1][0]["title"] == "初稿"
    assert state.reason_calls == []
    assert "[WARN] 重生成 JSON 解析失败，保留上一版: bad json" in _warns(state.logs)
    assert not any("重生成失败（详见" in x for x in state.consoles)


def test_r45b_gap_unexpected_generation_exception_still_propagates(tmp_path, monkeypatch):
    boom = RuntimeError("gap transport exploded")

    def _raise(req):
        raise boom

    state = _gap_harness(tmp_path, monkeypatch, prev_climax=2, new_climax=3,
                         handler=_raise)
    with pytest.raises(RuntimeError) as caught:
        state.module.main()
    assert caught.value is boom
    assert len(state.requests) == 1
    assert state.commits == []
    assert state.reason_calls == []
    assert not any("GAP 重生成失败" in x for x in _warns(state.logs))


def test_r45b_gap_degraded_reason_called_once_and_rejects(tmp_path, monkeypatch):
    def _reason(prev, new, novel, *, climax_rescue=False):
        return "时长塌缩（测试退化）"

    state = _gap_harness(
        tmp_path, monkeypatch, prev_climax=2, new_climax=3,
        handler=_ok_handler("{}"),
        parse_fn=lambda raw, **kw: _sample_regen(),
        reason_fn=_reason)
    assert state.module.main() == 0
    assert state.reason_calls == [("初稿", "重生稿", "甲在客栈。", False)]
    assert state.is_retry_degraded_calls == 0
    assert state.commits[-1][0]["title"] == "初稿"
    assert "[GAP] 重试版质量退化：时长塌缩（测试退化），回退保留上一版" in _warns(state.logs)
    assert any("重试版质量退化，回退保留上一版（时长塌缩（测试退化））" in x
               for x in state.consoles)


def _sample_regen():
    from test_r3_orchestration_equivalence import _sample_script

    return _sample_script("重生稿", rev="rev_regen")


def test_r45b_gap_zero_climax_rescue_keeps_waiver_and_accepts(tmp_path, monkeypatch):
    def _reason(prev, new, novel, *, climax_rescue=False):
        return None if climax_rescue else "台词失锚变多（测试软判据）"

    state = _gap_harness(
        tmp_path, monkeypatch, prev_climax=0, new_climax=1,
        handler=_ok_handler('{"shots": []}'),
        parse_fn=lambda raw, **kw: _sample_regen(),
        reason_fn=_reason)
    assert state.module.main() == 0
    assert state.reason_calls == [
        ("初稿", "重生稿", "甲在客栈。", False),
        ("初稿", "重生稿", "甲在客栈。", True),
    ]
    assert state.commits[-1][0]["title"] == "重生稿"
    assert any("[GAP] 零高潮救援：上一版 0 个高潮镜 → 重试版 1 个，采纳重试版"
               "（已豁免软判据：台词失锚变多（测试软判据））" in msg
               for msg in _warns(state.logs))
    assert any("零高潮救援：采纳重试版（+1 高潮镜）" in x for x in state.consoles)


def test_r45b_gap_zero_climax_rescue_still_rejects_hard_degrade(tmp_path, monkeypatch):
    def _reason(prev, new, novel, *, climax_rescue=False):
        return "时长塌缩（救援态仍硬拒）" if climax_rescue else "软判据留痕"

    state = _gap_harness(
        tmp_path, monkeypatch, prev_climax=0, new_climax=3,
        handler=_ok_handler('{"shots": []}'),
        parse_fn=lambda raw, **kw: _sample_regen(),
        reason_fn=_reason)
    assert state.module.main() == 0
    assert state.reason_calls == [
        ("初稿", "重生稿", "甲在客栈。", False),
        ("初稿", "重生稿", "甲在客栈。", True),
    ]
    assert state.commits[-1][0]["title"] == "初稿"
    assert "[GAP] 重试版质量退化：时长塌缩（救援态仍硬拒），回退保留上一版" in _warns(state.logs)
    assert not any("零高潮救援：采纳重试版" in x for x in state.consoles)

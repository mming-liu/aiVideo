"""Step01 plan_feasibility 拆分件：计划契约声明操作：decl/replan 操作语义/形状校验/区间归一。

R4-2.2（2026-12-06）：自 `step01_script_gen/plan_feasibility.py` 逐字节搬入，
纯结构拆分、业务语义零改动；公开名经 `plan_feasibility.py` 门面 re-export。
"""
from __future__ import annotations

from __future__ import annotations

import re

from step01_script_gen.timecode import (MIN_SHOT_DURATION,  # noqa: F401 公开面
                                      _estimate_duration,
                                        active_shot_cap)


from .voice_carrier import (
    plan_dialogue_lines,
    plan_narration_entries
)
from .beat_carrier import (
    BEAT_SEG_CARRIER,
    BeatRecord,
    safe_decl_int
)

#: 计划契约版本。缓存里的计划**必须**带同一版本才会被复用：旧计划没有承载字段，
#: 缺的是**登记信息**、不是内容——备份旧缓存后**重新产出首版计划**，
#: 不能误报「故事不可行」。
#:
#: v3（2026-09-30 复核第 4 轮 P2）：新增 `hook_spoken`——「钩子里哪几句必须由角色
#: 说出口」从**自由文本的猜测**（关键词 + 窗口）改成**显式声明**。旧计划没有这个
#: 字段 ⇒ 按既有机制备份并重新产出首版计划（不是「故事不可行」）。
#:
#: v4（2026-09-30 复核第 6 轮裁决）：新增第三种承载方式**图外旁白**——计划带编号
#: 旁白条目 `narration_lines`（`N1..Nn`，逐字原文叙述 + 出处 + 承载的事实），承载写作
#: `Bn/旁白k`；旁白与对白共用发声时长与预算。旧计划没有这个字段 ⇒ 同样备份重生成。
PLAN_CONTRACT_VERSION = 5
#: 从这一版起，计划走**结构化呈现协议**（`presentation_contract.v1`）——
#: 承载关系读 `presentation.fact_bindings`，不再解析 `｜承载：…` 文案。
PRESENTATION_MIN_VERSION = 6
#: 载体**区间**写法（模型自创）：`旁白1-5` / `台词1-2`——含义唯一，是"这一条节拍承载
#: 旁白1 到 旁白5"的简写。按工作包边界，这属于**表达**：保守规范化把它展开成逐条承载的
#: 多条节拍，并**同步重映射**所有节拍引用；语义错配（声明了承载、节拍其实不承载）留给规划器。
_RANGE_CARRIER_RE = re.compile("^(旁白|台词)([0-9]+)-([0-9]+)$")
#: 承载声明的**唯一文法**：`B 2 / 画面`、`B2/台词1`、`B` 与数字之间换行/夹 Unicode 空白
#: 都算数——容差就是 `str.isspace()` 那一套，与验收解析器过去用的 `decl.split()` **完全同一
#: 集合**。旧实现另列了一份空白名单（空格+制表符+全角空格），于是 `B 2/画面` 验收接受、
#: 重映射漏认：**合法**引用 0 问题 → 1 问题，越界的 `B 3/画面` 反过来被展开洗成 0 问题
#: （第 28 轮复核实测）。名单必然漂移 ⇒ 只留一份扫描器，两边都消费它的结果。
#: 承载声明的**唯一文法**——与旧的验收解析器**逐字相同**：先按原契约去掉**全部空白**
#: （`str.split()` 那一套：空格/制表/换行/全角空格/NBSP…），再按
#: `B<ASCII 数字>/<画面|台词k|旁白k>` 匹配。数字只认 ASCII `0-9`：`B²/画面` 这类一律
#: **不匹配**（第 29 轮复核：上一版扫描器用 `isdigit()` 放它进来，随后 `int()` 抛
#: `ValueError` 一路穿过生成前门，连契约诊断都没留下）。验收、旧域核验、重映射
#: 都消费这里的结果——判据只有一份，位置映射让重映射仍能只改数字那一段。
_DECL_REF_RE = re.compile("B([0-9]+)/(画面|台词([0-9]+)|旁白([0-9]+))")
def _flat_decl_text(text: str) -> tuple:
    """去掉全部空白 + **位置映射**：`(flat, pos)`，`pos[i]` 是 `flat[i]` 在**原文**里的下标."""
    _flat, _pos = [], []
    for _i, _c in enumerate(text):
        if _c.isspace():
            continue
        _flat.append(_c)
        _pos.append(_i)
    return "".join(_flat), _pos
#: **操作协议支持的键**（工作包 §4 C；**只此一处**，与
#: `_text_gen/deepseek_schema.REPLAN_OPS_SCHEMA` 的 properties 一致——有测试钉住漂移）。
#: 语义（每个键"缺席 / 空值 / 非空"三态都要能表达）：
#:
#: | 键 | 缺席 | `null` | 空值（`[]`/`""`） | 非空 |
#: |---|---|---|---|---|
#: | `dialogue_ops` | 不改 | **非法**（必填键） | `[]` = 不改 | 逐条替换台词 |
#: | `beat_ops` | 不改 | **非法**（必填键） | `[]` = 不改 | replace / insert_after / split |
#: | `fact_carriers` | 不改 | **非法**（必填键） | `[]` = 不改（"不改"只能这样表达；<br>整表清空不是合法终态：每条必保留事实都必须有承载） | 逐条声明承载（改台词/节拍时要求**逐项给全**） |
#: | `hook_carrier` | 不改（可省略） | 不改 | `""` = **清除**承载声明 | 设置（`B2/台词1`，多句用「；」） |
#: | `hook_spoken` | 不改（可省略） | 不改 | `[]` = **清除**"必须说出口" | 逐句设置（逐字原文） |
#: | `narration_lines` | 不改（可省略） | 不改 | `[]` = **清空**旁白表 | 整表设置（text/source/fact_refs） |
#:
#: `null` 的合法性**由 `required` 决定**：必填键给 `null` 不是"缺席"而是**违反 schema**
#: （`replan_ops_response_problems` 记 `illegal_response`——复核 2026-10-02 之三 P1）；
#: 可省略的声明键给 `null` 才是"这一项没有"。**缺席**一律读作「不改」（安全默认）。
#: **嵌套字段（条目里）另有一条硬规则**（复核 2026-10-02 之四 C）：那里的 `null` **不是**
#: "不改"、也不许被当默认值读——要"不改"就**省略那个键**；`beat_ops` 的
#: `op`/`new_text`/`new_carrier`/`parts`、旁白条目的 `text`/`source`/`fact_refs`、
#: 对象形态 `hook_carrier` 的 `beat`/`mode` 给 `null` 一律 `illegal_response`。
#: 许可范围由 `REPLAN_NULL_OK_KEYS` + schema 自己声明的 `null` 类型决定（提示同源渲染）。
DECL_OP_KEYS = ("fact_carriers", "hook_carrier", "hook_spoken", "narration_lines")
BASE_OP_KEYS = ("dialogue_ops", "beat_ops")
REPLAN_OP_KEYS = BASE_OP_KEYS + DECL_OP_KEYS
#: 声明键的**三态语义（唯一源）**：`键 → (空值是否算"要改", 空值的**模型面说法**)`。
#: `True` = 出现即"要改"（空值 = **显式清除**）；`False` = 空值只是"没什么可说"（= 不改）。
#:
#: 那句**模型面说法**由判据侧**渲染进提示**（`decl_semantics_clause()`），并且必须
#: **逐字**出现在请求 schema 的对应描述里——两个方向都由守卫用例逐键核对
#: （复核 2026-10-02 P2：提示把四个键的空值统称"清除"，而 `fact_carriers: []` 的裁决
#: 是"不改"：**提示与裁决自相矛盾**，模型照着提示写就会写错）。
#:
#: **不变量（复核 2026-10-02 P1）**：请求 schema 里 `required` 的键，其空值只能是 `False`
#: ——模型"没有话可说"时按 schema 填的缺省填充值必须是**安全**的。`hook_carrier` 曾经
#: 既必填、空串又等于清除：一份**零问题**的计划收到符合当时 schema 形态的"只修事实"
#: 响应，合法钩子承载被静默清掉，新增 `carrier_hook_unlabeled`。要么把键改成可省略
#: （省略 = 不改），要么给"清除"一个**非缺省**的显式记号——不能拿缺省值当清除用。
#: 由守卫用例 `test_plan_phase_c_declaration_ops.py::test_c06_*` / `test_c09_*` 钉住。
DECL_OP_SEMANTICS = {
    "fact_carriers": (False, "空数组 = 本批不改承载"),
    "hook_carrier": (True, "空串 = 清除这个声明"),
    "hook_spoken": (True, "空数组 = 清除这个声明"),
    "narration_lines": (True, "空数组 = 清空本集旁白表"),
}
#: 兼容视图：`{键: 空值是否算"要改"}`（`effective_decl_ops` 直接消费它）。
DECL_OP_EMPTY_MEANS_CHANGE = {k: v[0] for k, v in DECL_OP_SEMANTICS.items()}
def decl_semantics_clause() -> str:
    """声明键的空值语义渲染成**一句话**——提示里那段"三种写法"由它生成（不手抄）."""
    return "；".join("`%s` %s" % (_k, DECL_OP_SEMANTICS[_k][1]) for _k in DECL_OP_KEYS)
def effective_decl_ops(ops) -> list:
    """本批**确实要求改动**的声明键（工作包 §4 C：区分"缺席""没什么可说"与"显式清除"）.

    复核第 45 轮实测的缺口：`apply_replan_ops` 只读台词/节拍两类键，只给声明时直接落
    `no_change`——把"接口表达不了"记成"模型认为无需改动"。这个函数是**判定入口**：
    只要它非空（或有台词/节拍操作），本轮就必须真正走到应用器。

    - `fact_carriers: []` = 没什么可说（本键必填，"不改"只能这样表达）；
    - `hook_carrier: ""` / `hook_spoken: []` / `narration_lines: []` = **显式清除**，算要改；
    - **`null` = 缺席**（不改）：`null` 是模型用来表示"这一项没有"的填充值，与"清除"同形
      却意思相反——**可省略的**声明键一律按"不改"读（同类静默破坏：`{"narration_lines":
      null}` 旧实现会清空整张旁白表）。要清除就写**空串/空数组**。
      必填键（`fact_carriers`）不适用这条：它的 `null` 由 `replan_ops_response_problems`
      在更早一步判成 `illegal_response`（复核 2026-10-02 之三 P1）。
    """
    if not isinstance(ops, dict):
        return []
    _out = []
    for _k in DECL_OP_KEYS:
        if _k not in ops or ops.get(_k) is None:
            continue
        if DECL_OP_EMPTY_MEANS_CHANGE[_k]:
            _out.append(_k)                  # 出现（哪怕空值）就是要改
        elif isinstance(ops.get(_k), list) and ops.get(_k):
            _out.append(_k)                  # 空值 = 没什么可说（不改）
    return _out
#: 操作响应的**请求侧 schema**（唯一源）：本地响应校验按它核对形态，提示里"必填键"那句
#: 也由它渲染——请求 schema / 提示 / 应用器**三处同源**（工作包 §4 C 的裁决）。
from _text_gen.deepseek_schema import REPLAN_OPS_SCHEMA as _REPLAN_OPS_SCHEMA  # noqa: F401
REPLAN_RESPONSE_SCHEMA = _REPLAN_OPS_SCHEMA["schema"]
#: 必填键（顺序同 schema）：**不能给 `null`**——没有要改的就给类型空值。缺席（整个键不出现）
#: 仍按三态语义读作「不改」：那是**安全**的默认（等价于空数组，不丢任何模型说过的话）。
#: 复核 2026-10-02 之三 P1：应用器此前把必填键的 `null` 也当**缺席**读，违反严格 schema 的
#: 响应（`{"dialogue_ops": null}`）被静默"修好"——单独出现报 `no_change`、与别的操作同批
#: 还能应用。`null` 只允许落在**可省略的声明键**上（= 不改）。
REPLAN_REQUIRED_KEYS = tuple(REPLAN_RESPONSE_SCHEMA.get("required") or ())
#: **唯一允许 `null` 的顶层键**：可省略的声明键（三态语义里 `null` = 不改）。必填键、
#: 以及**任何嵌套字段**的 `null` 都不是合法取值（复核 2026-10-02 之四 C：字段**缺席**
#: 才是「不改」，`null` 是模型确实写了一个空值——嵌套上的 `null` 曾被当默认值/忽略照常应用）。
REPLAN_NULL_OK_KEYS = tuple(k for k in REPLAN_OP_KEYS if k not in REPLAN_REQUIRED_KEYS)
#: `hook_carrier` 的**历史对象形态**（`{"beat": 3, "mode": "台词2"}`）：请求 schema 的契约
#: 形态是字符串，对象形态只作兼容；键集合、类型与 `null` 规则跟其它嵌套字段**同一套**
#: （此前只核键集合，`mode: null` 会被归一成空载体，"模型写了个空值"没人报）。
HOOK_CARRIER_OBJ_SPEC = {"type": "object", "additionalProperties": False,
                         "properties": {"beat": {"type": "integer"},
                                        "mode": {"type": "string"}}}
#: 类型 → 中文说法（诊断**指认类型错**，不替模型圆场）。
_TYPE_SAY = {"array": "不是数组", "string": "必须是字符串", "object": "必须是对象",
             "integer": "非整数", "boolean": "必须是布尔值", "number": "不是数字"}
#: 本地响应校验**整块跳过**的字段路径（值由应用器的**安全归一**单源处理）：
#: 编号写法 `2` / `"2"` / `"B2"` 由 `coerce_ref_index` → `_coerce_op_index` 解析，
#: 轴不对 / 不是编号 / 越界各有结构化原因。**不能在形状层先判死**——那是**生产要求**：
#: agent_plan 通道把 json_schema 降级成 `json_object`，模型照着上下文里 `B2` 的写法回话
#: （2026-09-27 复核的现场：`int("B2")` 抛 ValueError ⇒ 整轮修订被记成拒收）。
#: 这些字段里**没有**归一能力的取值（字典/数组）同样由那条通道给出了原因。
SHAPE_SKIP_PATHS = ("beat_ops.[].index", "dialogue_ops.[].index",
                    "fact_carriers.[].index", "fact_carriers.[].beat")
def _type_say(spec) -> str:
    _t = spec.get("type")
    return " / ".join(_TYPE_SAY.get(x, "类型应为 %s" % x)
                      for x in (_t if isinstance(_t, list) else [_t]) if x)
def _type_ok(value, spec) -> bool:
    def _one(x):
        return {"array": lambda: isinstance(value, list),
                "string": lambda: isinstance(value, str),
                "object": lambda: isinstance(value, dict),
                "integer": lambda: isinstance(value, int) and not isinstance(value, bool),
                "boolean": lambda: isinstance(value, bool),
                "number": lambda: isinstance(value, (int, float))
                and not isinstance(value, bool)}.get(x, lambda: True)()
    _t = spec.get("type")
    _ts = [x for x in (_t if isinstance(_t, list) else [_t]) if x]
    return (not _ts) or any(_one(x) for x in _ts)
def _empty_value_say(spec) -> str:
    """该键"没有要改"时的类型空值写法（提示与诊断共用同一句话）."""
    return {"array": "`[]`", "string": "空串", "object": "`{}`"}.get(
        spec.get("type"), "类型空值")
def _null_declared(spec) -> bool:
    """schema **自己**声明了 `null` 才算合法取值（`"type": ["string", "null"]`）.

    当前请求 schema 里没有任何字段声明 `null`；除**显式约定的可选顶层声明键**
    （`REPLAN_NULL_OK_KEYS`）外，`null` 一律不是合法取值。
    """
    _t = spec.get("type")
    return "null" in (_t if isinstance(_t, list) else [_t])
def _shape_problems(value, spec: dict, path: str, *, null_ok: bool = False,
                    trail: tuple = ()) -> list:
    """递归核对一个值是否满足 schema 片段 → 问题清单（`path` 给人看、`trail` 给判据认）.

    判：类型、`enum`、**没定义过的键**（含嵌套条目里的）、**`null` 的位置**。
    **不判"条目内必填键缺失"**：那条留给应用器的**域内**判据——`beat_ops` 的 `op` 有
    既定默认（不写 = `replace`）、`parts` 只在 `split` 时有意义，应用器的报错也更具体
    （"第 N 条节拍：…"）。本地校验的职责是"模型说的话**没有被曲解**"，不是替应用器
    重新定义条目语义。
    **`null` ≠ 缺席**（复核 2026-10-02 之四 C）：字段**缺席**才是「不改」；`null` 是模型
    确实写了一个空值。嵌套字段一律非法（`beat_ops` 的 `op: null` 曾被当默认 `replace`
    照常应用）；`null_ok=True` 只由**已约定的可选顶层声明键**（三态语义）传入，或由
    schema 自己声明 `null` 类型。
    `SHAPE_SKIP_PATHS` 里的字段整块跳过（见那里的说明：它们的取值由**安全归一**单源处理）。
    """
    if ".".join(trail) in SHAPE_SKIP_PATHS:
        return []
    _out: list = []
    if value is None:
        if null_ok or _null_declared(spec):
            return []
        return ["%s 为 null——schema 里它是 %s，`null` 不是合法取值"
                "（要「不改」就**省略这个键**）" % (path, spec.get("type"))]
    if not _type_ok(value, spec):
        _out.append("%s %s（schema 要求 %s；现在是 %s）"
                    % (path, _type_say(spec), spec.get("type"), type(value).__name__))
        return _out                                  # 类型都不对，不再往下认结构
    _enum = spec.get("enum")
    if _enum and value not in _enum:
        _out.append("%s 只能是 %s（现在是 %r）"
                    % (path, " / ".join(str(x) for x in _enum), value))
    if isinstance(value, list) and isinstance(spec.get("items"), dict):
        for _i, _x in enumerate(value, 1):
            _out += _shape_problems(_x, spec["items"], "%s 第 %d 项" % (path, _i),
                                    null_ok=False, trail=trail + ("[]",))
    if isinstance(value, dict) and spec.get("properties"):
        _props = spec["properties"]
        if spec.get("additionalProperties") is False:
            _unk = sorted(k for k in value if k not in _props)
            if _unk:
                # **未知键不许丢**（复核 2026-10-02 之三 P1：旁白条目里的未知键此前被
                # 静默丢掉，模型写的东西没进计划、也没人知道）
                _out.append("%s 里有未定义的键 %s（schema 只允许 %s）"
                            % (path, "、".join(_unk), "、".join(_props)))
        for _k, _v in value.items():
            if _k in _props:
                _out += _shape_problems(_v, _props[_k], "%s 的 `%s`" % (path, _k),
                                        trail=trail + (_k,))
    return _out
def replan_ops_response_problems(ops) -> list:
    """**本地响应校验**（工作包 §4 C）：按请求 schema 核对模型回的操作 → 问题清单.

    判**形态**——有没有没定义过的键（含嵌套条目）、类型对不对、`null` 是不是落在了
    **可省略的声明键**上。语义（编号范围、载体是否合法、内容有没有变）仍由
    `apply_replan_ops` 判；两处职责分开，诊断才指得准。

    **不许替模型圆场**（复核 2026-10-02 之三 P1）：旁白 `text: 123` 旧实现被 `str()`
    成 `"123"`、旁白条目里的未知键被丢掉，整批照样"应用成功"（`stop_reason=ok`）；
    必填键的 `null` 又被当"缺席"读。三种都记问题，由应用器返回 `illegal_response`。

    **缺席 ≠ `null`**：整个键不出现仍按三态语义读作「不改」（安全默认，等价空数组），
    schema 里 `required` 的键只是**不许给 `null`**。**`null` 只允许落在可省略的声明键上**
    （`REPLAN_NULL_OK_KEYS`）——**嵌套字段**（`beat_ops[].op` / `.parts` / `.new_carrier`、
    旁白条目的 `text/source/fact_refs`、对象形态 `hook_carrier` 的 `beat/mode`）给 `null`
    一律记问题（复核 2026-10-02 之四 C：`op: null` 曾被当默认 `replace` 照常应用）。
    """
    if not isinstance(ops, dict):
        return ["响应不是 JSON 对象（现在是 %s）" % type(ops).__name__]
    _props = REPLAN_RESPONSE_SCHEMA.get("properties") or {}
    _out: list = []
    _unk = sorted(k for k in ops if k not in _props)
    if _unk:
        _out.append("未知操作键 %s（只支持 %s）" % ("、".join(_unk), "、".join(REPLAN_OP_KEYS)))
    for _k, _v in ops.items():
        if _k not in _props:
            continue
        if _v is None and _k in REPLAN_REQUIRED_KEYS:
            _out.append("必填键 `%s` 是 null——schema 里它是 %s，`null` 不是合法取值"
                        "（要「不改」就给 %s，或整个键省略）"
                        % (_k, _props[_k].get("type"), _empty_value_say(_props[_k])))
            continue
        if _k == "hook_carrier" and isinstance(_v, dict):
            # 历史兼容形态（对象）：键集合 / 类型 / `null` 与其它嵌套字段同一处判；
            # 取值合法性（编号越界、载体名）仍归声明解析器判。
            _out += _shape_problems(_v, HOOK_CARRIER_OBJ_SPEC, "`hook_carrier`",
                                    trail=(_k, "obj"))
            continue
        # 可省略的声明键的 `null`（= 不改）也走这里判：`null_ok` 是**活的**——
        # 上面不为它们开早退分支，否则"许可范围"就成了两处各判一次的空话。
        _out += _shape_problems(_v, _props[_k], "`%s`" % _k,
                                null_ok=(_k in REPLAN_NULL_OK_KEYS), trail=(_k,))
    return _out
def replan_response_shape_clause() -> str:
    """提示里"响应形态"那句——**由请求 schema 渲染**（不手抄键名与空值写法）.

    `null` 的许可范围与**本地响应校验**同一源（`REPLAN_NULL_OK_KEYS`）：提示教什么，
    校验就按什么判；嵌套字段的 `null` 两边都不许（复核 2026-10-02 之四 C）。
    """
    _req = "、".join("`%s`" % k for k in REPLAN_REQUIRED_KEYS)
    _defs = "、".join("%s→%s" % (k, _empty_value_say(REPLAN_RESPONSE_SCHEMA["properties"][k]))
                     for k in REPLAN_REQUIRED_KEYS)
    _opt = "、".join("`%s`" % k for k in REPLAN_NULL_OK_KEYS)
    return ("**`null` 只允许出现在可省略的声明键上**（%s）：必填键（%s）**不能给 `null`**"
            "（没有要改的就给 %s，或整个键省略 = 不改）；**条目里（含嵌套字段）的 `null` "
            "一律非法**——那些字段要「不改」就**省略那个键**，不要给 `null`。"
            "**没定义过的键一个都不许出现**（含条目里），类型也必须与 schema 一致"
            % (_opt, _req, _defs))
#: 承载表达方式的**种类（唯一源）**：`(解析用的种类名, 提示/schema 里的写法)`。
#: `画面` 无编号；`台词k` / `旁白k` 的 k 必须在范围内（`carrier_mode_problem` 判）。
#: 提示与 schema 描述里"可以写哪些载体"那句**由它渲染**——手抄一份的后果是模型只知道
#: "画面/台词k"，`旁白k` 这条**合法通道**永远用不上（复核 2026-10-02 之二 P2：
#: 应用器支持 `旁白k`，请求侧却没教；桩直传正确操作能过，真实请求不能）。
#: 解析出来的**种类名**（`parse_beat_carrier` 返回 `visual`/`dialogue`/`narration`）
#: → `(中文写法, 提示写法)`。判据、提示渲染与**应用器的载体规范化**都取这一份——
#: 各处手写"画面 / 台词 / 旁白"三件套，加第四种载体时必然漏改一处。
CARRIER_KIND_FORMS = {"visual": ("画面", "画面"),
                      "dialogue": ("台词", "台词k"),
                      "narration": ("旁白", "旁白k")}
#: 提示里"可以写哪些载体"的顺序与写法（由 `CARRIER_KIND_FORMS` 派生，不另抄一份）。
CARRIER_MODE_KINDS = tuple((CARRIER_KIND_FORMS[_k][0], CARRIER_KIND_FORMS[_k][1])
                           for _k in ("visual", "dialogue", "narration"))
def carrier_mode_hint() -> str:
    """提示 / 错误信息里"允许写哪些载体"的一句话（渲染自 `CARRIER_MODE_KINDS`）."""
    return "、".join("`%s`" % _hint for _kind, _hint in CARRIER_MODE_KINDS)
def carrier_mode_problem(mode, n_lines: int, n_narration: int) -> str:
    """承载表达方式的**结构**校验：`画面` / `台词k` / `旁白k`（k 在范围内）；"" = 通过.

    只判结构（种类与编号范围）："这条承载是否真演出了事实""画面与声音是否一致"这类
    **语义**判据归统一契约门（`plan_contract_problems`），不在这里造第二份。
    """
    _m = str(mode or "").strip()
    for _kind, _hint in CARRIER_MODE_KINDS:
        if _kind == "画面":
            continue
        if _m.startswith(_kind):
            _n = n_lines if _kind == "台词" else n_narration
            _k = _m[len(_kind):].strip()
            if not _k.isdigit() or int(_k) < 1:
                return "`%s` 里的编号不是正整数（应为 %s1..%s%d）" % (_m, _hint, _kind, _n)
            if int(_k) > _n:
                return "`%s` 越界（本批只有 %d 条%s）" % (_m, _n, _kind)
            return ""
    if _m == "画面":
        return ""
    return "`%s` 不是合法载体（只能是 %s）" % (_m, carrier_mode_hint())
def iter_decl_refs(text: str) -> list:
    """一段声明文本里的**全部**节拍引用，带**原始跨度**（单源文法）.

    每项是 7 元组 `(start, end, num_start, num_end, beat, kind, idx)`：

      · `start` / `end`：这条引用在**原文**里的跨度；
      · `num_start` / `num_end`：**节拍号数字**在原文里的跨度——重映射只替换这一段，
        `B`、`/` 与模型自己写的空白（含数字内部的空白，如 `B1 2/画面`）原样保留；
      · `beat` / `kind` / `idx`：结构化读数——旧域核验与新域映射**消费同一份**。

    判据 = `_DECL_REF_RE` 匹配**去掉空白后**的文本（与旧验收解析器同一份文法：`B1 2/画面`
    就是 `B12/画面`，`B12/画 面` 就是 `B12/画面`）；位置映射把 flat 里的跨度换回原文下标。
    非法字符（非 ASCII 数字、未知种类、长得不像节拍号的数字串）**不匹配** ⇒ 由调用方报
    "格式非法"，而不是让转换异常逃出去。
    """
    _flat, _pos = _flat_decl_text(text)
    _out = []
    for _m in _DECL_REF_RE.finditer(_flat):
        _beat = safe_decl_int(_m.group(1))
        _raw_idx = _m.group(3) or _m.group(4)
        _idx = safe_decl_int(_raw_idx) if _raw_idx else None
        if _beat is None or (_raw_idx and _idx is None):
            continue                           # 数字不像节拍号 ⇒ 当它没有写
        _kind = ("画面" if _m.group(2) == "画面"
                 else ("旁白" if _m.group(4) else "台词"))
        _a, _b = _m.span(1)
        _out.append((_pos[_m.start()], _pos[_m.end() - 1] + 1,
                     _pos[_a], _pos[_b - 1] + 1, _beat, _kind, _idx))
    return _out
def _decl_ref_problem(beat, n_beats) -> str:
    """一个节拍引用在**旧编号域**里的范围核验（`""` = 在范围内）.

    只核**节拍号**：展开会把后面的节拍整体后移，一个越界的节拍号可能**碰巧落进**合法
    范围（复核第 27 轮实测：2 条节拍 + `B3/画面`，展开后契约从报错变成通过）。台词/旁白
    序号不核——展开不改序号，越界的就是越界，契约门照样报得出来。
    """
    if not 1 <= int(beat) <= int(n_beats):
        return "节拍号 %s 越界（旧计划共 %d 条节拍）" % (beat, n_beats)
    return ""
def normalize_plan_ranges(plan):
    """**保守规范化（只做表达转换）**：载体区间展开 + 声明字段里的节拍引用重映射.

    返回 `(plan, changes)`；`changes` 为空表示**一个字节都不该改**（没有区间写法，
    或任一引用越界 ⇒ 整条计划原样返回）。

    这是一次**引用转换事务**（2026-10-01 复核第 27 轮 P1）：三件事要么一起成立、
    要么一个字都不改——

      ① **只改声明字段**：节拍引用只可能出现在「｜承载：…」段与 `hook_carrier` 里。
         事实的正文与「原文证据」是**事实本体与出处**，逐字保留。旧实现拿整条事实文本
         做替换：正文里字面的 `B3/画面` 会被一起改成 `B4/画面`（复核实测）。
      ② **先在旧编号域核验**：引用节拍号越界 ⇒ 整条计划不动，契约门照旧报它。
         旧实现把越界引用原样留着，展开把编号推高之后它**碰巧落进合法范围**，契约
         从报错变成**通过**（复核实测：2 条节拍 + `B3/画面`，问题 1 → 0）。非法引用
         不得因扩号变合法。区间上界超过条目数（`旁白1-9` 而只有 5 条旁白）同样不动
         ——那一步会替模型造出指向不存在条目的节拍。
      ③ **再映射到新编号域**，**只改数字**、保留模型自己写的空白（旧实现只认紧贴的
         `B2/画面`，含空格的**合法**声明漏改，于是规范化把一份本来通过的计划改成了
         不通过——复核实测）。

    展开规则（含义唯一才动）：
      · `载体：旁白1-5` ⇒ 5 条节拍，各自 `载体：旁白1`…`载体：旁白5`，
        `节拍／本镜信息目的／原文依据` **逐字复制**（只有载体段不同）；
      · 事实的 `承载：Bn/旁白k` 与 `hook_carrier` 里的 `Bn/…` 随编号平移；若原来那条节拍
        被拆开、而声明里的声音条目正在区间内 ⇒ 指向**真正承载它的那一条**；
      · `载体：旁白3-3`（退化区间）也只改写载体段，不拆；
      · **没有区间写法就原样返回**——"展开"不许凭空补出承载（例如 ch2 根本没有区间表达）；
      · 语义错配（`B1/旁白1` 但 B1 标的是 `画面`）**不动**，交规划器。

    幂等：展开后不再有区间写法 ⇒ 再调用一次 `changes` 为空、计划逐字不变。
    """
    from .evidence_diag import FACT_CARRIER_SEG  # R4-2.2 懒加载（循环引用消解/FORCE_LAZY）
    if not isinstance(plan, dict):
        return plan, []
    _beats = plan.get("shot_beats")
    if not isinstance(_beats, list) or not _beats:
        return plan, []
    _records = []
    for _b in _beats:
        try:
            _records.append(BeatRecord.parse(_b))
        except Exception:                      # noqa: BLE001
            return plan, []                    # 解析不了就整体不动（宁可不改）
    # 声音条目的条数：区间上界不许超过它，否则这一步会替模型造出指向不存在条目的节拍
    _counts = {"台词": len(plan_dialogue_lines(plan)),
               "旁白": len(plan_narration_entries(plan))}
    _changes, _new_beats, _start = [], [], {}
    for _i, _rec in enumerate(_records):
        _val = "".join(str(_rec.get(BEAT_SEG_CARRIER) or "").split())
        _m = _RANGE_CARRIER_RE.match(_val)
        _start[_i + 1] = len(_new_beats) + 1
        if not _m:
            _new_beats.append(_rec)
            continue
        _kind = _m.group(1)
        _a, _b = safe_decl_int(_m.group(2)), safe_decl_int(_m.group(3))
        if _a is None or _b is None:
            # 数字长得不像编号（超长串）：含义不唯一 ⇒ 不动，交契约门报"标注非法"
            _new_beats.append(_rec)
            continue
        if _b < _a or _a < 1 or _b > _counts.get(_kind, 0):
            _new_beats.append(_rec)            # 倒区间 / 上界越界：含义不唯一 ⇒ 不动，交规划器
            continue
        _parts = []
        for _k in range(_a, _b + 1):
            _part = BeatRecord.parse(_rec.render())   # 逐字复制，只改载体段
            _part.set_carrier("dialogue" if _kind == "台词" else "narration", _k)
            _parts.append(_part)
            _new_beats.append(_part)
        _changes.append({"beat": _i + 1, "range": _val,
                         "parts": list(range(_start[_i + 1], _start[_i + 1] + len(_parts)))})
    if not _changes:
        return plan, []

    # ---- ① 声明站点：节拍引用**只**允许出现在这两个字段里 ----
    _facts = plan.get("required_facts")
    _facts = _facts if isinstance(_facts, list) else []
    _sites = []                                # (事实下标, 段下标, 段文本)
    for _i, _f in enumerate(_facts):
        if not isinstance(_f, str):
            continue
        for _si, _seg in enumerate(_f.split("｜")):
            if _seg.strip().startswith(FACT_CARRIER_SEG):
                _sites.append((_i, _si, _seg))
    _hook = str(plan.get("hook_carrier") or "")

    # ---- ② 旧编号域核验：任何一处节拍号越界 ⇒ **整条计划不动** ----
    for _txt in [_seg for _, _, _seg in _sites] + ([_hook] if _hook else []):
        for _ref in iter_decl_refs(_txt):
            if _decl_ref_problem(_ref[4], len(_records)):
                return plan, []

    def _target(_b: int, _kindw, _idx) -> int:
        """一个 `Bn/…` 引用在展开后应当指向的节拍号（调用前已核验 `_b` 在旧域内）."""
        _s = _start.get(_b)
        if _s is None:
            return _b                          # 兜底：核验之后不该走到这里
        _ch = next((c for c in _changes if c["beat"] == _b), None)
        if _ch is None:
            _shift = sum(len(c["parts"]) - 1 for c in _changes if c["beat"] < _b)
            return _b + _shift                 # 前面的节拍被拆开 ⇒ 编号整体平移
        if _kindw in ("台词", "旁白") and _idx is not None:
            _first = int(_ch["range"].split("-")[0][len(_kindw):])
            _last = int(_ch["range"].split("-")[1])
            if _kindw == _ch["range"][:len(_kindw)] and _first <= _idx <= _last:
                return _ch["parts"][_idx - _first]   # 指向**真正承载它**的那一条
        return _s                              # 画面/不匹配 ⇒ 落在拆开后的第一条，交契约门判

    def _remap(_txt: str) -> str:
        """声明文本里的节拍号 → 新编号域；**只换数字那一段**，其余字符（含空白）原样.

        与旧域核验消费的是**同一份** `iter_decl_refs` 结果——不再是"另一套正则碰巧很像"。
        """
        _refs = iter_decl_refs(_txt)
        if not _refs:
            return _txt
        _buf, _pos = [], 0
        for _s_, _e_, _ns, _ne, _b, _kindw, _idx in _refs:
            _buf.append(_txt[_pos:_ns])
            _buf.append(str(_target(_b, _kindw, _idx)))
            _pos = _ne
        _buf.append(_txt[_pos:])
        return "".join(_buf)

    # ---- ③ 应用：新节拍表 + 声明字段重映射（其余字段一个字节不动） ----
    _out = dict(plan)
    _out["shot_beats"] = [r.render() for r in _new_beats]
    # S03（2026-11-14）：节拍被拆分/重编号后，因果链的 `（Bk）` 身份同步重映射；
    # 找不到唯一对应节拍的引用改成「未落节拍」并留说明。
    from shared.execution_semantics import remap_causal_refs
    for _causal_note in remap_causal_refs(
            _out, plan.get("shot_beats") or [], _out["shot_beats"]):
        print("[WARN] %s" % _causal_note)
    if _sites:
        _new_facts = list(_facts)
        for _i, _si, _seg in _sites:
            _segs = str(_new_facts[_i]).split("｜")
            _segs[_si] = _remap(_seg)
            _new_facts[_i] = "｜".join(_segs)
        _out["required_facts"] = _new_facts
    if _hook:
        _out["hook_carrier"] = _remap(_hook)
    return _out, _changes

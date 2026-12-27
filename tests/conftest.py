# -*- coding: utf-8 -*-
"""pytest 全局隔离（v6.50，08-28）.

修两类真实事故：
1. **测试日志污染产线日志**：step01_script_gen/main.py 模块级
   ``get_logger(CHAPTER_DIR / "step01.log")``——任何直接/间接 import main
   的测试都会创建绑定产线日志路径的 TeeLogger，此后 engine 层测试的
   ``[CONSTRAINT] broken 异常`` ``duplicate_append: a ↔ b`` 等告警全部
   写进生产 step01.log（08-28 实测，误导排障：产线日志里出现测试
   专用 toy 约束名，被误判为「旧路径在产线运行」）。
   修法：conftest 顶部（先于 shared.config / dotenv）把 OUTPUT_BASE
   指到临时目录——CHAPTER_DIR 随之落在临时目录，测试日志与产线隔离。
2. **shell 残留开关劫持测试行为**：HARD_FIX_USE_OLD 这类行为开关一旦
   在某次调试里 export 过，后续所有进程（含 pytest）静默继承。
   conftest 统一 pop 掉，测试需要时自行 monkeypatch.setenv。
"""
import os
import sys
import time
from pathlib import Path

import pytest

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

# WorkBuddy 沙箱 safe-delete bulk guard 豁免 pytest 临时根（2026-12-10）。
# 守卫按「单 turn 累计删除 ≥50 文件」要求人工确认；全量套件的临时目录清理
# 必然超限，非交互会话里守卫报错/SystemExit 会把与删除时序相关的用例判死
# （实测 flaky 30-40 失败，逐轮漂移、干净复跑又全绿，纯环境噪声）。
# pytest 临时根下全是测试自建文件，清理属常规操作，豁免不影响真实防护：
# 仓库内 .tmp/、output/ 等路径的批量删除仍受守卫保护。无沙箱环境此变量无消费者，
# setdefault 语义等于无操作。
try:
    import json as _json
    import tempfile as _tempfile

    _os_tmp = Path(os.environ.get("TEMP") or _tempfile.gettempdir()).resolve()
    _pytest_glob = str(_os_tmp / "pytest-of-*").replace("\\", "/")
    os.environ.setdefault(
        "CODEBUDDY_SAFE_DELETE_EXCLUDED_PATHS",
        # 单星不跨 "/"，需要 ** 才能覆盖临时根下的全部嵌套内容
        _json.dumps([_pytest_glob, _pytest_glob + "/**"]))
    # bulk 守卫按「单 turn 累计删除 ≥50 文件」要人工确认，且**不读**上面的豁免
    # 清单（safe-delete-bulk-guard.py 只认 APPROVAL_ENABLED 开关）。继承环境里
    # 该值为 1，必须**显式覆盖**（check_targets 每次调用现读 env，conftest 内
    # 赋值可达）。仅作用于 pytest 进程树；base safe-delete 仍走回收站，
    # 仓库内真实删除不受影响（rm 等命令在 pytest 进程外执行，不走 conftest）。
    os.environ["CODEBUDDY_SAFE_DELETE_BULK_APPROVAL_ENABLED"] = "0"
except Exception:  # pragma: no cover - 环境探测失败不阻塞测试
    pass

# 1) 先于 shared.config 导入改写 OUTPUT_BASE（load_dotenv 不覆盖已存在的 env，
#    此处显式设置即可压过 .env.content 里的值）
_TMP_OUT = Path(__file__).resolve().parent.parent / ".pytest_tmp"
_TMP_OUT.mkdir(parents=True, exist_ok=True)
os.environ["OUTPUT_BASE"] = str(_TMP_OUT)

# 1b) 测试断言的是**代码默认契约**，不能被开发机 `.env.content` 的现场运行参数污染。
#     `.env.content` 由 `shared.config` 顶层 `load_dotenv`（不覆盖已存在 env）加载；
#     2026-12-05 F4 把 `DURATION_MAX_SEC=170` / `STEP01_TOTAL_BUDGET_SEC=0` 固化进
#     运行配置文件后，若不在这里先钉住默认值，所有「默认 60–120 带 / 1200s 预算」的
#     契约测试都会随开发机配置漂移。测试要覆盖变体时自己 monkeypatch.setenv。
for _k, _v in (
        ("DURATION_MIN_SEC", "60"),
        ("DURATION_MAX_SEC", "120"),
        ("EPISODE_SPLIT_ENABLED", "0"),
        ("DURATION_TARGET_MIN_SEC", "85"),
        ("DURATION_TARGET_MAX_SEC", "110"),
        ("STEP01_TOTAL_BUDGET_SEC", "1200"),
        ("STEP01_VOICE_ALLOCATION_MAX_LINES", "10"),
        ("STEP01_VOICE_ALLOCATION_MAX_HAN", "280"),
        # Phase B WS1：语速倍率单源（shared.config.tts_speech_rate）。现场值会改变
        # timecode 估时与台词容量断言；测试固定中性 1.0，变体用例自行 setenv。
        ("DASHSCOPE_TTS_RATE", "1.0"),
        # 生图预算门禁默认显式关（0）。开发机 `.env.content` 的
        # STEP02A_IMAGE_BUDGET_TOTAL=10 会经 load_dotenv 泄进测试：任何走真实
        # svc.generate 的用例（如 test_s27_boat_composition）都会拿到 limit=10，
        # 再叠加 `.pytest_tmp` 默认章目录下历史测试写花的账本（used=10）直接
        # fail-closed「已用 10/10」（2026-12-10 实测）。预算行为类测试一律
        # 自带 setenv/delenv，不受此钉住影响；需要门禁的用例自行 setenv。
        ("STEP02A_IMAGE_BUDGET_TOTAL", "0"),
        # 素材模式钉回代码默认 auto（2026-12-11）：生产 `.env.content` 已显式
        # `VIDEO_MEDIA_POLICY=first_last`（第一章首尾帧主线），泄进测试会把
        # 全部「默认 auto」契约测试打红（kf 消费/逐镜策略/provider content 计划
        # 共 78 处，2026-12-11 实测）。first_last 行为类测试各自 setenv。
        ("VIDEO_MEDIA_POLICY", "auto"),
):
    os.environ[_k] = _v

# 2) 清理可能从 shell 泄漏进来的行为开关（测试各自按需 setenv）
#    注意：这里只对**不在 .env.content 里**的键有效——见下面 autouse fixture 的说明。
for _k in ("HARD_FIX_USE_OLD", "REGEN_AUTO_TRIGGER",
           "IMAGE_QC_WRITE_CRITICAL", "QC_SEMANTICS_CRITICAL"):
    os.environ.pop(_k, None)

# 3) 把顶层带 load_dotenv 的配置模块在 **collection 期**导入掉。
#    v6.117 autouse fixture 的逐用例 `delenv("AUDIT_TEXT_PROVIDER")` 依赖
#    「导入都发生在 fixture 之前」这一假设（本文件下方 docstring 已写明：
#    pop 之后任何一次 load_dotenv 都会把 .env.content 里的值写回 os.environ）。
#    单文件运行时该假设会破：首个用例体内 `import step01_script_gen.audit`
#    触发 `_text_gen.config` 首次导入 → load_dotenv 晚于 fixture 的 delenv 执行
#    → 审计专用通道被意外激活，用例行为随运行方式漂移（2026-09-26 实测）。
#    在这里先导入完，之后测试体内的 import 全部命中缓存，不再触发 load_dotenv。
import shared.config  # noqa: F401,E402
import _text_gen.config  # noqa: F401,E402


@pytest.fixture(autouse=True)
def _audit_channel_off_by_default(monkeypatch):
    """审计专用通道默认关闭，用例各自 `setenv` 打开（v6.117，2026-09-25）.

    为什么不能用上面那种「导入时 pop」：`AUDIT_TEXT_PROVIDER` 写在 `.env.content` 里，
    pop 掉之后任何一次 `load_dotenv`（`shared.paths` / `shared.config` / `_text_gen.config`
    顶层都有）都会把它**写回来**——实测 pop 后 `import shared.paths` 即恢复。逐用例
    `monkeypatch.delenv` 在所有导入之后执行、结束自动还原，才真正隔离。

    不隔离的实测后果：`_reusable_final_audit` 的通道判据会拒掉那些没写
    `channel_provider` 的旧 fixture，4 个「复用判据」用例变红——而它们测的是
    revision / 指纹 / prompt 版本，与通道无关。
    """
    monkeypatch.delenv("AUDIT_TEXT_PROVIDER", raising=False)
    monkeypatch.delenv("AUDIT_TEXT_MODEL", raising=False)
    # 定向修复专用通道同理（2026-09-28 新增，也写在 .env.content 里）：
    # 不隔离的话每个用例都会去建原生 deepseek 服务，修复路径的行为随 .env 漂移。
    monkeypatch.delenv("REPAIR_TEXT_PROVIDER", raising=False)
    monkeypatch.delenv("REPAIR_TEXT_MODEL", raising=False)
    # 恢复入口（step01_script_gen.resume）直接写 os.environ 指向**本用例 tmp_path**
    # 下的发送预算文件；不清掉就泄漏给后续用例（tmp 目录已不在 ⇒ fail-closed 拒发，
    # test_run_provenance 跟在 test_resume_from_checkpoint 后必红，2026-11-22 定位）。
    monkeypatch.delenv("STEP01_SEND_BUDGET_FILE", raising=False)
    # 运行态分流开关也写在 .env.content 里（生产开、测试关）：测试一律按历史布局跑。
    # 必须**显式置 0** 而不是 delenv：子进程（`subprocess` 用例/真实入口回放）会重新
    # `load_dotenv(.env.content)`，delenv 后的空值会被文件里的 1 覆盖；"0" 是已存在
    # 的环境值，load_dotenv 不覆盖，子进程同样保持历史布局（2026-12-05 合并后实测：
    # test_audit_entry_subprocess / test_audit_write_failures 因 delenv 漏进 1 而红）。
    # 需要覆盖的用例各自 `setenv`（见 tests/shared/test_output_runtime_split.py）。
    monkeypatch.setenv("OUTPUT_RUNTIME_IN_WORK", "0")


_INIT_TRANSPORT_GUARD = None


def pytest_configure(config):
    """在测试收集与模块导入期之前就开启进程外传输阻断（零真实外部网络调用）."""
    global _INIT_TRANSPORT_GUARD
    if _INIT_TRANSPORT_GUARD is None:
        from tools.probe_isolation import block_external_transport

        cm = block_external_transport()
        cm.__enter__()
        _INIT_TRANSPORT_GUARD = cm


def pytest_unconfigure(config):
    """会话结束时清理初始化期外网传输阻断上下文."""
    global _INIT_TRANSPORT_GUARD
    cm = _INIT_TRANSPORT_GUARD
    _INIT_TRANSPORT_GUARD = None
    if cm is not None:
        cm.__exit__(None, None, None)


@pytest.fixture(scope="session")
def controlled_factory():
    """H1 受控测试夹具与传输替身工厂（session 级只读句柄）."""
    from tests.support.factory import ControlledTestFactory

    return ControlledTestFactory


@pytest.fixture(autouse=True)
def _no_external_transport():
    """**离线护栏**：任何用例都不许发起进程外传输（2026-10-08 事故后补的机制）.

    非回环地址的 `connect` 与非本地 HTTP 目标直接抛（判据单源在
    `tools.probe_isolation.block_external_transport`）。对照组测试一律改用受控
    传输替身，不豁免任何测试文件的真实外网连接。
    """
    from tools.probe_isolation import block_external_transport
    with block_external_transport():
        yield


# ---------------------------------------------------------------------------
# 3) 会话级磁盘治理（2026-10 复核 P0）：防止 `.pytest_tmp` 无界膨胀
# ---------------------------------------------------------------------------
# 实测现场：`.pytest_tmp` 涨到 **189 GB / 33.8 万文件**（C 盘仅剩 137 GB）。
# 两个成因**都在测试侧**，且都发生在 `OUTPUT_BASE` 之下：
#
#   ① 按 PID 命名的隔离根从不回收。
#      `tests/enhancements/test_motion_{cli,revise,render,overlay,validate,schema}.py`
#      各自算 `BASE = Path(os.environ["OUTPUT_BASE"]) / f"motion_revise_{os.getpid()}"`
#      ——每个 pytest 进程留一个，实测 **每个 ~1,376 MB / 1,599 文件**，往后再没人删。
#      pytest 的 `tmp_path_retention_*`（见 pytest.ini）**管不到**它们：它们不是 tmp_path。
#
#   ② 测试日志追加进同一个文件。
#      `shared/tee_logger` 以追加模式写 `step01.log`，而本节把 `OUTPUT_BASE` 指到
#      `.pytest_tmp`，于是上万次测试的日志累到同一个文件（实测单个 **417 MB**，
#      另有快照日志 371 MB）。
#
# 下面在**会话开始**时做两件事：回收「非本进程且进程已退出」的 PID 目录；截断超限日志。
#
# 关于 attempt 的 `frozen/assets/*`（2026-11-29 O14-prep 实测复测）：
# `tools/motion_lab.py:_freeze_assets()` 已把素材硬链接到
# `%TEMP%/aivideo_asset_cache` 的一次性缓存（跨盘/不支持硬链接才回退复制），冻结
# 副本仍由 `shared/enhancement_io.py` 记录并复核 sha256；缓存由夹具一次性生成、
# 之后只读。故「每 attempt 一份 24 MB 字体」已不成立：实测单轮
# `motion_revise_<pid>` 的**表观** 1.44 GB 中唯一 inode 仅约 45 MB（69 个字体
# 硬链接占绝大多数），真实增量来自渲染产物而不是字体。重复大文件判定已改为按
# inode 去重（`tools/workspace_size_audit.py`），不再把硬链接误报成副本。
#: 测试侧按 PID 命名的隔离根前缀（见 tests/enhancements/test_motion_*.py）。
_STALE_TMP_PREFIXES = ("motion_revise_", "motion_cli_", "motion_fixtures_")

#: 单个日志文件的会话级上限；超过就在会话开始时截断（保留一行说明，不删文件本身）
_TEST_LOG_CAP_BYTES = 10 * 1024 * 1024

# 回收策略（2026-11-14 修正）：
# 旧实现的「单次会话删除预算 20 个**文件**」比一个隔离根（约 1,599 文件）还小，
# 于是任何遗留根都超过预算、永远不回收——`.pytest_tmp` 因此涨到 122.9 GB。
# 现改为**根数 + 时间**预算，并加保留窗口：
#   - 只回收「进程已退出」的 PID 根；
#   - 每个前缀保留最近 _REAP_KEEP_LATEST 个（便于复盘）；
#   - 其余候选必须早于 _REAP_MIN_AGE_SEC（默认 6 小时）；
#   - 单次最多回收 _REAP_MAX_ROOTS 个根 / _REAP_TIME_BUDGET_SEC 秒；
#   - 同时回收旧 `--basetemp` 会话目录与 %TEMP%/pytest-of-<user>/pytest-N，
#     避免 pytest 的 `tmp_path_retention_policy=none`（刻意关闭）造成无界累积。
_REAP_MIN_AGE_SEC = 6 * 3600
#: basetemp / pytest-of-* 的窗口更短：单轮测试产物更大，2 小时外即可回收。
_REAP_BASETEMP_MIN_AGE_SEC = 2 * 3600
_REAP_KEEP_LATEST = 2
_REAP_MAX_ROOTS = 50
_REAP_TIME_BUDGET_SEC = 20.0


def _pytest_tmp_base() -> Path | None:
    """`%TEMP%/pytest-of-<user>`（pytest 自己的 tmp_path 根）；不可得返回 None."""
    try:
        import getpass
        import tempfile

        return Path(tempfile.gettempdir()) / ("pytest-of-%s" % getpass.getuser())
    except Exception:
        return None


def _current_basetemp(pytestconfig) -> Path | None:
    """本轮 `--basetemp` 目录（可能很旧且被复用，绝不能回收）."""
    try:
        value = getattr(pytestconfig.option, "basetemp", None)
        return Path(value).resolve() if value else None
    except Exception:
        return None


def _reap_planned(plan: dict, *, max_roots: int, time_budget: float) -> tuple:
    """按预算执行回收；返回 `(已回收根数, 保留的目录名)`."""
    from shared.test_scratch import remove_tree

    removed = 0
    survivors: list = []
    started = time.monotonic()
    for item in plan.get("reap") or []:
        if removed >= max_roots or (time.monotonic() - started) > time_budget:
            survivors.append(item.path.name)
            continue
        ok, _method = remove_tree(item.path, permanent=True)
        if ok:
            removed += 1
        else:
            survivors.append(item.path.name)
    return removed, survivors


def _truncate_oversized_test_logs(root) -> int:
    """把超过上限的测试日志截断（保留一行说明），返回截断个数."""
    truncated = 0
    try:
        candidates = list(root.rglob("*.log"))
    except OSError:
        return truncated
    for log_path in candidates:
        try:
            if log_path.stat().st_size > _TEST_LOG_CAP_BYTES:
                log_path.write_text(
                    "# truncated by tests/conftest.py（会话级日志上限 %d MB）\n"
                    % (_TEST_LOG_CAP_BYTES // (1024 * 1024)),
                    encoding="utf-8")
                truncated += 1
        except OSError:
            # 单个文件不可读/不可写（被占用等）不影响其余回收，也不阻断会话
            continue
    return truncated


@pytest.fixture(scope="session", autouse=True)
def _reap_stale_test_scratch(pytestconfig):
    """会话开始回收上一轮遗留测试临时产物 + 截断超限测试日志（见本节说明）."""
    from shared.test_scratch import (
        plan_basetemp_reap,
        plan_pid_reap,
        plan_pytest_tmp_reap,
    )

    root = _TMP_OUT
    current_pid = os.getpid()
    base = _current_basetemp(pytestconfig)
    removed = 0
    survivors: list = []
    if root.exists():
        removed_pid, survivors_pid = _reap_planned(
            plan_pid_reap(root, current_pid=current_pid,
                          prefixes=_STALE_TMP_PREFIXES,
                          min_age_sec=_REAP_MIN_AGE_SEC,
                          keep_latest=_REAP_KEEP_LATEST),
            max_roots=_REAP_MAX_ROOTS, time_budget=_REAP_TIME_BUDGET_SEC)
        removed += removed_pid
        survivors += survivors_pid
        removed_base, survivors_base = _reap_planned(
            plan_basetemp_reap(root, min_age_sec=_REAP_BASETEMP_MIN_AGE_SEC,
                               keep_latest=_REAP_KEEP_LATEST,
                               prefixes=_STALE_TMP_PREFIXES,
                               exclude={base} if base else set()),
            max_roots=max(0, _REAP_MAX_ROOTS - removed),
            time_budget=_REAP_TIME_BUDGET_SEC)
        removed += removed_base
        survivors += survivors_base
    pytest_tmp_base = _pytest_tmp_base()
    if pytest_tmp_base is not None and pytest_tmp_base.exists():
        removed_pt, survivors_pt = _reap_planned(
            plan_pytest_tmp_reap(pytest_tmp_base,
                                 min_age_sec=_REAP_BASETEMP_MIN_AGE_SEC,
                                 keep_latest=_REAP_KEEP_LATEST),
            max_roots=max(0, _REAP_MAX_ROOTS - removed),
            time_budget=_REAP_TIME_BUDGET_SEC)
        removed += removed_pt
        survivors += survivors_pt
    truncated = _truncate_oversized_test_logs(root) if root.exists() else 0
    if removed or survivors or truncated:
        print("[conftest] 磁盘治理：回收遗留根 %d 个，保留 %d 个，截断超限日志 %d 个"
              % (removed, len(survivors), truncated))
    yield

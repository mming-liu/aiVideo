# -*- coding: utf-8 -*-
"""S06 拆分回归：直跑 `step04_merge/main.py` 时 parts 必须看到同一份主模块状态.

`python step04_merge/main.py ...` 只会把文件注册成 `__main__`，不会注册
`step04_merge.main`。parts 在调用点用 `importlib.import_module("step04_merge.main")`
读取 `_logger`/`_AUDIO_MODE` 等运行状态；若入口不登记别名，会二次导入出独立
模块对象，候选日志与配置分裂。这里用子进程执行入口头部（去掉真正跑合并的
`main()` 尾块），直接断言 `__main__` 与 import 结果同一对象。
"""
from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

_PROBE = textwrap.dedent(
    r"""
    import importlib
    import sys
    import types
    from pathlib import Path

    root = Path.cwd()
    path = root / "step04_merge" / "main.py"
    src = path.read_text(encoding="utf-8")
    cut = src.rindex('\nif __name__ == "__main__":')
    src = src[:cut]

    sys.path.insert(0, str(root))
    fake_cli = types.ModuleType("step04_merge.cli")
    fake_cli.parse_bootstrap = lambda: None
    sys.modules["step04_merge.cli"] = fake_cli

    mod = types.ModuleType("__main__")
    mod.__file__ = str(path)
    mod.__package__ = ""
    sys.modules["__main__"] = mod
    sys.argv = [str(path)]
    exec(compile(src, str(path), "exec"), mod.__dict__)

    imported = importlib.import_module("step04_merge.main")
    assert imported is mod, "直跑入口未把 __main__ 登记为 step04_merge.main"
    assert sys.modules.get("step04_merge.main") is mod, "别名被二次导入覆盖"
    print("ALIAS_OK")
    """
)


def test_direct_script_registers_main_module_alias(tmp_path):
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["OUTPUT_BASE"] = str(tmp_path / "out")
    env.pop("STEP04_MAIN_ALIAS", None)
    done = subprocess.run(
        [sys.executable, "-c", _PROBE],
        cwd=str(ROOT), env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=120,
    )
    assert done.returncode == 0, (done.stdout[-2000:], done.stderr[-2000:])
    assert "ALIAS_OK" in done.stdout, done.stdout

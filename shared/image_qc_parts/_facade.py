"""image_qc facade 的动态符号解析（monkeypatch 兼容层）.

Q04 把 shared/image_qc.py 拆成 facade + parts 之后，既有测试仍大量使用
``monkeypatch.setattr(shared.image_qc, <name>, ...)`` 桩化质检入口（如
``_opencode_vision_chat`` / ``_get_qc_session`` / ``should_run_qc`` /
``QC_PROMPT_VERSION`` 等）。monkeypatch 只替换 facade 命名空间，若 parts 模块
在导入期用 ``from ... import name`` 把实现绑死到自己的全局，桩就不再生效。

因此 parts 内部对这些符号一律经本模块的 ``facade`` 代理访问：每次属性读取都
从 ``sys.modules["shared.image_qc"]`` 重新解析，桩替换立即生效。parts 之间
纯函数/常量（不参与打桩）仍可直接 import，避免无谓的动态查找。
"""
from __future__ import annotations

import sys
from typing import Any

_FACADE_MODULE = "shared.image_qc"


class _FacadeProxy:
    """按名解析 ``shared.image_qc`` 命名空间上的模块级符号."""

    __slots__ = ()

    def _module(self):
        module = sys.modules.get(_FACADE_MODULE)
        if module is None:
            raise AttributeError(
                f"{_FACADE_MODULE} 尚未导入，无法解析 parts 依赖的 facade 符号")
        return module

    def __getattr__(self, name: str) -> Any:
        module = self._module()
        try:
            return getattr(module, name)
        except AttributeError:
            raise AttributeError(
                f"{_FACADE_MODULE} 缺少符号 {name!r}：parts 符号必须由 facade 重新导出"
            ) from None

    def __setattr__(self, name: str, value: Any) -> None:
        # 会话单例（_QC_SESSION/_QC_SESSION_DIRTY）由 facade 持有：
        # tests 直接赋值 image_qc._QC_SESSION，生产路径的读写也必须落在 facade。
        setattr(self._module(), name, value)


facade = _FacadeProxy()

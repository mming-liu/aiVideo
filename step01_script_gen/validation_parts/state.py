"""Step01 validation 拆分件：跨 part 共享的可变运行态（logger / novel_text 缓存）——唯一属主，
消费方一律经本模块属性读写（`_state.<name>`），不得复制值。

R4-2.1（2026-12-06）：自 `step01_script_gen/validation.py` 逐字节搬入，
纯结构拆分、业务语义零改动；公开名经 `validation.py` 门面 re-export。
"""
from __future__ import annotations

from __future__ import annotations


import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_PROJECT_ROOT))


from shared.paths import step01_log_file
from shared.tee_logger import get_logger


# 懒加载 logger（避免模块导入时配置未就绪）
_logger = None
def _get_logger():
    global _logger
    if _logger is None:
        _logger = get_logger(step01_log_file(), console_level="INFO")
    return _logger
# 模块级变量：存储当前待验证的小说原文
_novel_text_for_validation = ""
def _set_novel_text(text: str) -> None:
    """设置待验证的小说原文。"""
    global _novel_text_for_validation
    _novel_text_for_validation = text


# 单次 run 内已落盘的校验告警：仅去重诊断日志，不参与任何结构化判据。
_WARNED_VALIDATION_MESSAGES: set[tuple[str, str]] = set()


def reset_validation_warn_dedup() -> None:
    """开始新一次运行/独立校验时清空日志去重状态。"""
    _WARNED_VALIDATION_MESSAGES.clear()


def warn_validation_once(category: str, message: str) -> bool:
    """同一 run 内同一 `(category, message)` 仅写一次 warn；返回本次是否写入."""
    key = (str(category), str(message))
    if key in _WARNED_VALIDATION_MESSAGES:
        return False
    _WARNED_VALIDATION_MESSAGES.add(key)
    _get_logger().warn(str(message))
    return True

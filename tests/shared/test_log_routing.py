"""A5 回归：生产日志必须经 resolve_log_file 落点，不得直接写 chapter_dir()/stepXX.log。

这样 isolated_log_context（plan-only、候选模式）才能约束所有写入。
离线静态检查，不导入模块，不写任何文件。
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCANNED = [
    "step02a_frame_gen/asset_gen.py",
    "step02a_frame_gen/main.py",
    "step02b_video_gen/main.py",
    "shared/style_prefix.py",
    "_image_gen/agnes_provider.py",
]
DIRECT = re.compile(r'get_logger\(\s*chapter_dir\(\)\s*/\s*"step0\w*\.log"')


def test_no_direct_chapter_log_writers_in_routed_modules():
    offenders = []
    for rel in SCANNED:
        text = (ROOT / rel).read_text(encoding="utf-8")
        for m in DIRECT.finditer(text):
            offenders.append((rel, text[: m.start()].count("\n") + 1))
    assert offenders == [], offenders


def test_isolated_log_context_redirects_resolve_log_file(tmp_path):
    from shared import log_utils

    with log_utils.isolated_log_context(tmp_path) as target:
        assert log_utils.resolve_log_file("step02a.log") == Path(target) / "step02a.log"
    assert log_utils.current_log_dir() is None

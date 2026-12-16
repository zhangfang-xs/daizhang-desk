"""Windows 上 Python 3.11 的 strftime 遇到中文会报 UnicodeEncodeError（CI 实测），代码里不许用带中文的日期格式。"""

import re
from datetime import date
from pathlib import Path

from daizhang.core.digest import cn_date

ROOT = Path(__file__).resolve().parents[1] / "daizhang"
# f"{d:%m月%d日}"、strftime("%Y年") 这类：格式说明符和中文在同一个格式串里
BAD = re.compile(r"(\{[^{}]*:[^{}]*%[A-Za-z][^{}]*[^\x00-\x7f][^{}]*\})|(strftime\(\s*[\"'][^\"']*[^\x00-\x7f])")


def test_no_chinese_in_date_formats():
    hits = []
    for p in ROOT.rglob("*.py"):
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            if BAD.search(line):
                hits.append(f"{p.relative_to(ROOT.parent).as_posix()}:{n}: {line.strip()}")
    assert not hits, "\n".join(hits)


def test_pattern_catches_bad_formats():
    assert BAD.search('x = f"{d:%m月%d日}"')
    assert BAD.search("d.strftime('%Y年')")
    assert not BAD.search('x = f"{d:%m}月{d:%d}日"')


def test_cn_date():
    assert cn_date(date(2026, 1, 5)) == "2026年01月05日"

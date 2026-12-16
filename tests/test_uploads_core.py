from datetime import datetime, timedelta
from pathlib import Path

import pytest

from daizhang.core.uploads import (
    DEFAULT_MAX_BYTES,
    LinkState,
    RateLimiter,
    UploadError,
    archive_dir,
    check_file,
    hash_token,
    link_problem,
    new_token,
    safe_component,
    stored_name,
    token_matches,
)

NOW = datetime(2026, 12, 15, 10, 0, 0)


def test_token_random_and_hashed():
    a, b = new_token(), new_token()
    assert a != b and len(a) >= 40
    h = hash_token(a)
    assert h != a and len(h) == 64
    assert token_matches(a, h)
    assert not token_matches(b, h)


def test_link_problem():
    ok = LinkState(NOW + timedelta(days=1), None)
    assert link_problem(ok, NOW) is None
    assert link_problem(None, NOW) == "链接无效"
    assert link_problem(LinkState(NOW, None), NOW) == "链接已过期"
    assert link_problem(LinkState(NOW + timedelta(days=1), NOW), NOW) == "链接已作废"


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("../../etc/passwd", "passwd"),
        ("..\\..\\windows\\win.ini", "win.ini"),
        ("C:\\Users\\x\\流水.pdf", "流水.pdf"),
        ('a<b>c:"d|e?f*.pdf', "a_b_c__d_e_f_.pdf"),
        ("  .hidden. ", "hidden"),
        ("..", "未命名"),
        ("", "未命名"),
        ("CON.pdf", "_CON.pdf"),
        ("nul", "_nul"),
    ],
)
def test_safe_component(raw, expected):
    assert safe_component(raw) == expected


def test_safe_component_long_name_keeps_suffix():
    name = "很" * 300 + ".xlsx"
    out = safe_component(name)
    assert len(out) <= 120 and out.endswith(".xlsx")


def test_check_file():
    assert check_file("11月 银行流水.PDF", 1000) == "11月 银行流水.PDF"
    with pytest.raises(UploadError, match="类型"):
        check_file("病毒.exe", 1000)
    with pytest.raises(UploadError, match="类型"):
        check_file("没有扩展名", 1000)
    with pytest.raises(UploadError, match="空"):
        check_file("a.pdf", 0)
    with pytest.raises(UploadError, match="太大"):
        check_file("a.pdf", DEFAULT_MAX_BYTES + 1)
    assert check_file("a.pdf", 5, max_bytes=5) == "a.pdf"


def test_archive_dir_layout(tmp_path: Path):
    d = archive_dir(tmp_path, "C001", "青禾商贸（示例）", "2026-11", "银行流水")
    assert d == tmp_path / "C001_青禾商贸（示例）" / "2026-11" / "银行流水"


def test_archive_dir_cannot_escape(tmp_path: Path):
    d = archive_dir(tmp_path, "..", "..", "..", "..")
    assert tmp_path.resolve() in d.resolve().parents


def test_stored_name_unique():
    a = stored_name("a.pdf", NOW)
    b = stored_name("a.pdf", NOW)
    assert a != b
    assert a.startswith("20261215-100000_") and a.endswith("_a.pdf")


def test_rate_limiter():
    t = [0.0]
    rl = RateLimiter(2, 60, clock=lambda: t[0])
    assert rl.allow("ip1") and rl.allow("ip1")
    assert not rl.allow("ip1")
    assert rl.allow("ip2")
    t[0] = 61
    assert rl.allow("ip1")

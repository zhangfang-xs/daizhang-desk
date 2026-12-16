"""隐私检查：会进 git 的文件里不能有真实企业代码、手机号、本机路径、真实邮箱。

另外可以在仓库根目录放一个 .privacy-words.txt（已被 .gitignore 排除，不会提交），
每行一个自己的私人词（真名、私人域名、本机文件夹名等），测试会确认它们没进仓库。
"""

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

# 统一社会信用代码：18 位，登记管理部门码 + 机构类别码 + 6 位行政区划 + 9 位组织机构代码 + 校验位
CREDIT_CODE = re.compile(r"(?<![0-9A-Z])[1-9ANY][1-9][0-9]{6}[0-9A-HJ-NPQRTUWXY]{10}(?![0-9A-Z])")
PHONE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+\.)+[A-Za-z]{2,}")
LOCAL_PATH = re.compile(r"(?i)\b[C-Z]:[\\/](Users|tools|Documents|Desktop)\b")
PRIVATE_WORDS_FILE = ROOT / ".privacy-words.txt"
ALLOWED_EMAIL_DOMAINS = ("example.com", "users.noreply.github.com", "anthropic.com")


def _tracked_files() -> list[Path]:
    try:
        # -z：中文文件名不转义（默认会变成 "docs/\\351..."，那样就漏扫了）
        out = subprocess.run(["git", "ls-files", "-z", "-co", "--exclude-standard"], cwd=ROOT, capture_output=True,
                             text=True, encoding="utf-8", check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("没有 git")
    files = []
    for line in filter(None, out.split("\0")):
        p = ROOT / line
        if p.is_file() and p.suffix.lower() in {".py", ".md", ".json", ".html", ".css", ".toml", ".txt", ".ps1",
                                                ".yml", ".yaml", ".cfg", ".ini", ""} and p.name != "LICENSE":
            files.append(p)
    return files


def test_no_private_data_in_repo():
    problems = []
    for p in _tracked_files():
        if p.name == "test_privacy.py":
            continue
        text = p.read_text(encoding="utf-8", errors="ignore")
        rel = p.relative_to(ROOT).as_posix()
        for m in CREDIT_CODE.finditer(text):
            problems.append(f"{rel}: 像真实统一社会信用代码 {m.group()}")
        for m in PHONE.finditer(text):
            problems.append(f"{rel}: 像手机号 {m.group()}")
        for m in EMAIL.finditer(text):
            if not m.group().lower().endswith(ALLOWED_EMAIL_DOMAINS):
                problems.append(f"{rel}: 邮箱 {m.group()}")
        for m in LOCAL_PATH.finditer(text):
            problems.append(f"{rel}: 本机路径 {m.group()}")
        for w in _private_words():
            if w in text:
                problems.append(f"{rel}: 私人词（见 .privacy-words.txt 第 {_private_words().index(w) + 1} 行）")
    assert not problems, "\n".join(problems)


def _private_words() -> list[str]:
    if not PRIVATE_WORDS_FILE.is_file():
        return []
    lines = PRIVATE_WORDS_FILE.read_text(encoding="utf-8").splitlines()
    return [x.strip() for x in lines if x.strip() and not x.lstrip().startswith("#")]


def test_chinese_file_names_are_scanned():
    names = {p.relative_to(ROOT).as_posix() for p in _tracked_files()}
    assert "docs/部署.md" in names and "docs/设计说明.md" in names


def test_demo_company_names_are_marked():
    from daizhang.demo import DEMO_CLIENTS

    for name, *_ in DEMO_CLIENTS:
        assert name.endswith("（示例）"), name


def test_credit_code_pattern_works():
    assert CREDIT_CODE.search("91110108MA01ABCD2X")
    assert not CREDIT_CODE.search("DEMO0000000000001")

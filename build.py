#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""build.py — memkit 打包与发布（生成可移植 zip/whl 风格分发包）

无需第三方工具，仅标准库 zipfile。产物可离线分发给任何有 Python 3.10+ 的机器。

用法：
  python build.py                 # 生成 dist/memkit-<ver>.zip 与 .tar.gz
  python build.py --check         # 只做发布前检查（不打包）
"""

from __future__ import annotations

import argparse
import hashlib
import io
import os
import re
import sys
import tarfile
import time
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
DIST = HERE / "dist"

# 打包白名单（宁少不多：不把临时/测试产物带出去）
INCLUDE = [
    "memkit.py",
    "connect.py",
    "install.sh",
    "memkit.json",
    "README.md",
    "LICENSE",
    "CHANGELOG.md",
    "docs/install-checklist.md",
    "docs/source-review.md",
    "docs/usage.md",
    "docs/compat.md",
    "docs/troubleshooting.md",
]


def version() -> str:
    src = (HERE / "memkit.py").read_text(encoding="utf-8")
    m = re.search(r'^VERSION\s*=\s*"([^"]+)"', src, re.M)
    return m.group(1) if m else "0.0.0"


def check_python_version() -> None:
    if sys.version_info < (3, 10):
        raise SystemExit(f"需要 Python 3.10+，当前 {sys.version.split()[0]}")
    import sqlite3
    c = sqlite3.connect(":memory:")
    try:
        c.execute("CREATE VIRTUAL TABLE t USING fts5(a)")
    except sqlite3.OperationalError:
        raise SystemExit("当前 Python 的 SQLite 未编译 FTS5，memkit 无法运行")
    finally:
        c.close()


def preflight() -> list[str]:
    problems: list[str] = []
    for rel in INCLUDE:
        p = HERE / rel
        if not p.exists():
            problems.append(f"缺失必需文件: {rel}")
            continue
        if p.is_file() and p.stat().st_size == 0:
            problems.append(f"空文件: {rel}")
    # 许可必须存在且非占位
    lic = HERE / "LICENSE"
    if lic.exists():
        txt = lic.read_text(encoding="utf-8")
        if len(txt) < 200 or "TODO" in txt:
            problems.append("LICENSE 过短或仍是占位符")
    # 版本一致性：CHANGELOG 必须含当前 VERSION 段
    ver = version()
    cl = HERE / "CHANGELOG.md"
    if cl.exists() and f"## [{ver}]" not in cl.read_text(encoding="utf-8"):
        problems.append(f"CHANGELOG.md 缺少 {ver} 版本段")
    # 断言数一致性：README 写的 selftest 项数必须与实际断言数相符
    mk = (HERE / "memkit.py").read_text(encoding="utf-8")
    n_check = len([1 for ln in mk.splitlines()
                   if re.match(r"^\s+check\(", ln) and not ln.strip().startswith("def check")])
    rd = (HERE / "README.md").read_text(encoding="utf-8")
    m = re.search(r"selftest\s+#\s*(\d+)\s*项内置断言", rd)
    if m and int(m.group(1)) != n_check:
        problems.append(f"README 称 selftest {m.group(1)} 项，实际 check() 调用 {n_check} 处")
    return problems


def build_zip(ver: str) -> Path:
    DIST.mkdir(exist_ok=True)
    out = DIST / f"memkit-{ver}.zip"
    root = f"memkit-{ver}"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for rel in INCLUDE:
            p = HERE / rel
            if not p.exists():
                continue
            z.write(p, f"{root}/{rel}")
        z.writestr(f"{root}/VERSION", ver + "\n")
    return out


def build_tar(ver: str) -> Path:
    DIST.mkdir(exist_ok=True)
    out = DIST / f"memkit-{ver}.tar.gz"
    root = f"memkit-{ver}"
    fixed_mtime = int(time.mktime((2026, 11, 30, 0, 0, 0, 0, 0, 0)))
    with tarfile.open(out, "w:gz") as t:
        for rel in INCLUDE:
            p = HERE / rel
            if not p.exists():
                continue
            info = t.gettarinfo(str(p), arcname=f"{root}/{rel}")
            info.uid = info.gid = 0
            info.uname = info.gname = "root"
            info.mtime = fixed_mtime
            with p.open("rb") as f:
                t.addfile(info, f)
        # 与 zip 保持一致：带上 VERSION，便于程序判别已解包版本
        data = (ver + "\n").encode()
        vi = tarfile.TarInfo(f"{root}/VERSION")
        vi.size, vi.mtime = len(data), fixed_mtime
        vi.uid = vi.gid = 0
        vi.uname = vi.gname = "root"
        vi.mode = 0o644
        t.addfile(vi, io.BytesIO(data))
    return out


def checksums(paths: list[Path]) -> Path:
    lines = []
    for p in paths:
        h = hashlib.sha256(p.read_bytes()).hexdigest()
        lines.append(f"{h}  {p.name}")
    out = DIST / "SHA256SUMS"
    # 必须显式 newline="\n"：Path.write_text 默认做平台换行翻译，
    # Windows 上会写成 CRLF，导致 Linux 的 sha256sum -c 全部报文件名带 \r 而 FAILED。
    out.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="只检查不打包")
    args = ap.parse_args()

    check_python_version()
    problems = preflight()
    if problems:
        print("预检失败：")
        for p in problems:
            print("  -", p)
        return 1
    ver = version()
    print(f"预检通过 · memkit {ver} · Python {sys.version.split()[0]}")
    if args.check:
        return 0

    z = build_zip(ver)
    t = build_tar(ver)
    sums = checksums([z, t])
    print(f"产物:")
    for p in (z, t, sums):
        print(f"  {p}  {p.stat().st_size:,} B")
    print(f"\n分发后安装：")
    print(f"  unzip memkit-{ver}.zip && cd memkit-{ver} && bash install.sh")
    return 0


if __name__ == "__main__":
    sys.exit(main())

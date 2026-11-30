#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""memkit connect — 一键接入各 AI 工具的 MCP 配置生成器

支持的宿主（2026-11 核对）：
  claude-code   Anthropic 官方 CLI，MCP user/project 双作用域
  claude-desktop Claude 桌面版 claude_desktop_config.json
  codex         OpenAI Codex CLI（~/.codex/config.toml）
  cursor        Cursor（.cursor/mcp.json）
  vscode        VS Code + Copilot（.vscode/mcp.json，servers 键）
  windsurf      Windsurf（~/.codeium/windsurf/mcp_config.json）
  cline         Cline 扩展（cline_mcp_settings.json）
  continue      继续（config.json 的 mcpServers）
  gemini        Gemini CLI（~/.gemini/settings.json）
  qwen          Qwen Code（~/.qwen/settings.json）
  opencode      OpenCode（~/.config/opencode/opencode.json）
  dsh           DSH（经 mcp 桥，或用其 Cordis 插件生态替代）
  workbuddy     WorkBuddy（~/.workbuddy/mcp.json）

用法：
  python connect.py list                      # 列出全部宿主与配置路径
  python connect.py show claude-code          # 只打印配置片段
  python connect.py install claude-code       # 写入（自动备份，幂等）
  python connect.py install all               # 全部自动检测到的宿主
  python connect.py verify                    # 对已装宿主做握手校验
  python connect.py file <目标.md>            # 文件通道：把只读注入块并入项目文档（幂等）
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
MEMKIT_PY = HERE / "memkit.py"
DEFAULT_ROOT = Path(os.environ.get("MEMKIT_ROOT", str(Path.home() / ".memkit")))

# 文件通道的定界标记：只替换标记内那一段，标记外的人工内容一律不动
MARK_BEGIN = "<!-- memkit:static:BEGIN -->"
MARK_END = "<!-- memkit:static:END -->"


def _py() -> str:
    return os.environ.get("MEMKIT_PYTHON", sys.executable)


def _entry() -> dict[str, Any]:
    return {
        "command": _py(),
        "args": [str(MEMKIT_PY), "--root", str(DEFAULT_ROOT), "mcp"],
    }


# 每个宿主：路径解析器 + 合并方式 + 备注
HOSTS: dict[str, dict[str, Any]] = {
    "claude-code": {
        "kind": "cli",
        "note": "官方 CLI 自带 mcp 子命令，交给它自己写最稳（含 user/project 作用域）",
        "cmd": lambda scope: ["claude", "mcp", "add", "memkit", "-s", scope, "--",
                              _py(), str(MEMKIT_PY), "--root", str(DEFAULT_ROOT), "mcp"],
        "scope": "user",
    },
    "claude-desktop": {
        "kind": "json",
        "path": lambda: _desktop_cfg(),
        "key": "mcpServers",
        "note": "Claude 桌面版需完全退出后重启才加载 MCP",
    },
    "codex": {
        "kind": "toml",
        "path": lambda: Path.home() / ".codex" / "config.toml",
        "note": "Codex CLI 用 TOML；无文件时自动创建",
    },
    "cursor": {
        "kind": "json",
        "path": lambda: Path.home() / ".cursor" / "mcp.json",
        "key": "mcpServers",
        "note": "Cursor 也支持项目级 .cursor/mcp.json",
    },
    "vscode": {
        "kind": "json",
        "path": lambda: Path.home() / ".vscode" / "mcp.json",
        "key": "servers",
        "note": "VS Code Copilot MCP 用 servers 键（不是 mcpServers）；也可放项目 .vscode/mcp.json",
    },
    "windsurf": {
        "kind": "json",
        "path": lambda: Path.home() / ".codeium" / "windsurf" / "mcp_config.json",
        "key": "mcpServers",
        "note": "Windsurf 只认 ~/.codeium/windsurf/mcp_config.json",
    },
    "cline": {
        "kind": "json",
        "path": lambda: Path.home() / ".cline" / "cline_mcp_settings.json",
        "key": "mcpServers",
        "note": "VS Code 的 Cline 扩展",
    },
    "continue": {
        "kind": "json",
        "path": lambda: Path.home() / ".continue" / "config.json",
        "key": "mcpServers",
        "note": "Continue 扩展；老版本可能用 experimental.modelContextProtocolServers",
    },
    "gemini": {
        "kind": "json",
        "path": lambda: Path.home() / ".gemini" / "settings.json",
        "key": "mcpServers",
        "note": "Gemini CLI",
    },
    "qwen": {
        "kind": "json",
        "path": lambda: Path.home() / ".qwen" / "settings.json",
        "key": "mcpServers",
        "note": "Qwen Code CLI",
    },
    "opencode": {
        "kind": "json",
        "path": lambda: Path.home() / ".config" / "opencode" / "opencode.json",
        "key": "mcp",
        "note": "OpenCode 的 mcp 段要求 type=local + command 数组",
    },
    "workbuddy": {
        "kind": "json",
        "path": lambda: Path.home() / ".workbuddy" / "mcp.json",
        "key": "mcpServers",
        "note": "写入后需到连接器管理页对 memkit 点「信任」才生效",
    },
    "dsh": {
        "kind": "json",
        "path": lambda: Path.home() / ".dsh" / "mcp.json",
        "key": "mcpServers",
        "note": "DSH 走 MCP 桥；也可改用其 Cordis 插件（二者不冲突）",
    },
}


def _desktop_cfg() -> Path:
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA", Path.home() / "AppData/Roaming")) / "Claude" / "claude_desktop_config.json"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
    return Path.home() / ".config" / "Claude" / "claude_desktop_config.json"


def _json_entry(host: str) -> dict[str, Any]:
    """不同宿主的条目形状差异：opencode 要 type+command 数组。"""
    e = _entry()
    if host == "opencode":
        return {"type": "local", "command": [e["command"], *e["args"]], "enabled": True}
    return e


def _toml_text() -> str:
    e = _entry()
    args = ", ".join(json.dumps(a) for a in e["args"])
    return (
        "\n[mcp_servers.memkit]\n"
        f'command = {json.dumps(e["command"])}\n'
        f"args = [{args}]\n"
    )


def _backup(p: Path) -> Path | None:
    if not p.exists():
        return None
    bak = p.with_suffix(p.suffix + f".bak.{datetime.now():%Y%m%d%H%M%S}")
    shutil.copy2(p, bak)
    return bak


def install_one(host: str, dry: bool = True) -> dict[str, Any]:
    """dry=True 只返回将写入的片段，不落盘（默认）。必须显式 dry=False 才写。"""
    if host not in HOSTS:
        return {"host": host, "ok": False, "error": "unknown host"}
    spec = HOSTS[host]
    res: dict[str, Any] = {"host": host, "note": spec.get("note", "")}

    if spec["kind"] == "cli":
        exe = spec["cmd"](spec["scope"])[0]
        if not shutil.which(exe):
            res.update(ok=False, error=f"{exe} 不在 PATH，跳过")
            return res
        cmd = spec["cmd"](spec["scope"])
        if dry:
            res.update(ok=True, dry_run=True, cmd=" ".join(cmd))
            return res
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
        res.update(ok=proc.returncode == 0, output=(proc.stdout or "").strip(),
                   error=(proc.stderr or "").strip() or None, cmd=" ".join(cmd))
        return res

    p: Path = spec["path"]()
    res["path"] = str(p)

    if spec["kind"] == "toml":
        if dry:
            res.update(ok=True, dry_run=True, snippet=_toml_text())
            return res
        p.parent.mkdir(parents=True, exist_ok=True)
        existing = p.read_text(encoding="utf-8") if p.exists() else ""
        if "[mcp_servers.memkit]" in existing:
            res.update(ok=True, skipped="已存在")
            return res
        bak = _backup(p)
        with p.open("a", encoding="utf-8", newline="\n") as f:
            f.write(_toml_text())
        res.update(ok=True, backup=str(bak) if bak else None)
        return res

    # JSON 类
    if dry:
        res.update(ok=True, dry_run=True, snippet=json.dumps({spec["key"]: {"memkit": _json_entry(host)}},
                                                             ensure_ascii=False, indent=2))
        return res
    p.parent.mkdir(parents=True, exist_ok=True)
    data: dict[str, Any] = {}
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8") or "{}")
        except json.JSONDecodeError as e:
            res.update(ok=False, error=f"现有文件不是合法 JSON，未改动：{e}")
            return res
    bak = _backup(p)
    bucket = data.setdefault(spec["key"], {})
    if not isinstance(bucket, dict):
        res.update(ok=False, error=f"现有 {spec['key']} 不是对象，未改动")
        return res
    bucket["memkit"] = _json_entry(host)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    res.update(ok=True, backup=str(bak) if bak else None)
    return res


def detect() -> list[str]:
    """检测本机存在哪些宿主（有配置文件或 CLI 即可）。"""
    found: list[str] = []
    for name, spec in HOSTS.items():
        if spec["kind"] == "cli":
            if shutil.which(spec["cmd"](spec["scope"])[0]):
                found.append(name)
        else:
            p = spec["path"]()
            if p.exists() and ("Claude" in str(p) or "workbuddy" in str(p)):
                found.append(name)
            elif p.exists():
                found.append(name)
            elif p.parent.exists():
                found.append(name)
    return found


def verify() -> int:
    """对 memkit 做一次真实 MCP 握手（与宿主无关的通用校验）。"""
    msgs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                    "clientInfo": {"name": "verify", "version": "1"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
         "params": {"name": "memory_list", "arguments": {}}},
    ]
    proc = subprocess.run(
        [_py(), str(MEMKIT_PY), "--root", str(DEFAULT_ROOT), "mcp"],
        input="\n".join(json.dumps(m) for m in msgs) + "\n",
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    out: dict[int, dict] = {}
    for line in (proc.stdout or "").splitlines():
        try:
            o = json.loads(line)
            out[o.get("id")] = o
        except json.JSONDecodeError:
            continue
    ok = True
    ver = out.get(1, {}).get("result", {}).get("protocolVersion")
    tools = out.get(2, {}).get("result", {}).get("tools", [])
    print(f"协议版本: {ver or 'FAIL'}")
    print(f"工具数:   {len(tools)}")
    print(f"root:     {DEFAULT_ROOT}")
    if not ver:
        ok = False
    if not tools:
        ok = False
    if 3 not in out:
        print("memory_list 调用: FAIL")
        ok = False
    else:
        print("memory_list 调用: OK")
    print("VERIFY", "PASSED" if ok else "FAILED")
    return 0 if ok else 1


def install_file_channel(target: Path, query: str | None = None, dry: bool = True) -> dict[str, Any]:
    """文件通道：把 brief --static 的产物以标记块形式并入目标 Markdown，幂等可刷新。

    用标记块而非整文件覆盖，因为目标是用户的 AGENTS.md / CLAUDE.md —— 里面还有人写的内容，
    整覆盖等于删人家文件。标记块让"只替换自己那一段"成为唯一行为。
    """
    res: dict[str, Any] = {"host": "file", "path": str(target)}
    cmd = [_py(), str(MEMKIT_PY), "--root", str(DEFAULT_ROOT), "brief"]
    if query:
        cmd.append(query)
    cmd += ["--static"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
    except OSError as e:
        res.update(ok=False, error=f"无法执行 memkit.py: {e}")
        return res
    if proc.returncode != 0:
        res.update(ok=False, error=(proc.stderr or proc.stdout or "").strip()[:400])
        return res
    block = f"{MARK_BEGIN}\n{proc.stdout.strip()}\n{MARK_END}\n"

    old = target.read_text(encoding="utf-8") if target.exists() else ""
    if MARK_BEGIN in old and MARK_END in old:
        head, _, rest = old.partition(MARK_BEGIN)
        _, _, tail = rest.partition(MARK_END)
        new = head + block + tail.lstrip("\n")
        action = "refreshed"
    else:
        new = (old.rstrip("\n") + "\n\n" if old.strip() else "") + block
        action = "appended"

    res.update(action=action, bytes=len(block.encode("utf-8")))
    if dry:
        res.update(ok=True, dry_run=True, snippet=block[:300] + ("…" if len(block) > 300 else ""))
        return res
    target.parent.mkdir(parents=True, exist_ok=True)
    bak = _backup(target)
    target.write_text(new, encoding="utf-8", newline="\n")
    res.update(ok=True, backup=str(bak) if bak else None)
    return res


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 1
    cmd = argv[1]
    if cmd == "list":
        print(f"{'host':<16}{'类型':<6}说明")
        print("-" * 78)
        for name, spec in HOSTS.items():
            where = spec.get("note", "")
            print(f"{name:<16}{spec['kind']:<6}{where}")
        print("\n已检测到本机存在:", ", ".join(detect()) or "（无）")
        return 0
    if cmd == "show" and len(argv) >= 3:
        host = argv[2]
        spec = HOSTS.get(host)
        if not spec:
            print(f"unknown host: {host}")
            return 1
        if spec["kind"] == "toml":
            print(_toml_text())
        elif spec["kind"] == "cli":
            print(" ".join(spec["cmd"](spec["scope"])))
        else:
            print(f"# {spec['path']()}")
            print(json.dumps({spec["key"]: {"memkit": _json_entry(host)}}, ensure_ascii=False, indent=2))
        return 0
    if cmd == "install":
        # 默认 dry-run：不加 --apply 绝不写任何文件
        apply_ = "--apply" in argv
        argv = [a for a in argv if a != "--apply"]
        targets = argv[2:] or ["all"]
        if targets == ["all"]:
            targets = detect()
            if not targets:
                print("未检测到任何宿主，请显式指定：python connect.py install claude-code")
                return 1
        if not apply_:
            print("== DRY RUN（不会写任何文件；加 --apply 才真正写入）==\n")
        rc = 0
        for h in targets:
            r = install_one(h, dry=not apply_)
            flag = "OK " if r.get("ok") else "FAIL"
            print(f"[{flag}] {h}" + (f" -> {r.get('path') or r.get('cmd')}" if r.get("path") or r.get("cmd") else ""))
            if r.get("backup"):
                print(f"        备份: {r['backup']}")
            if r.get("skipped"):
                print(f"        跳过: {r['skipped']}")
            if r.get("error"):
                print(f"        错误: {r['error']}")
                rc = 1
            if r.get("snippet"):
                for ln in r["snippet"].splitlines():
                    print(f"        {ln}")
        if not apply_:
            print("\n确认无误后加 --apply 落地：python connect.py install <host> --apply")
        return rc
    if cmd == "verify":
        return verify()
    if cmd == "file":
        # 文件通道：默认 dry-run，与 install 一致
        apply_ = "--apply" in argv
        rest = [a for a in argv[2:] if a != "--apply"]
        if not rest:
            print("用法: python connect.py file <目标.md> [query] [--apply]")
            print("示例: python connect.py file ./AGENTS.md '告警抑制' --apply")
            return 1
        target = Path(rest[0]).expanduser()
        query = rest[1] if len(rest) > 1 else None
        if not apply_:
            print("== DRY RUN（不会写任何文件；加 --apply 才真正写入）==\n")
        r = install_file_channel(target, query=query, dry=not apply_)
        flag = "OK " if r.get("ok") else "FAIL"
        print(f"[{flag}] file -> {r.get('path')}")
        if r.get("action"):
            print(f"        动作: {r['action']}（{r.get('bytes')} B）")
        if r.get("backup"):
            print(f"        备份: {r['backup']}")
        if r.get("snippet"):
            print("        片段:")
            for ln in r["snippet"].splitlines():
                print(f"          {ln}")
        if r.get("error"):
            print(f"        错误: {r['error']}")
            return 1
        if not apply_:
            print("\n确认无误后加 --apply 落地")
        return 0
    print(f"unknown command: {cmd}")
    return 1


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    sys.exit(main(sys.argv))

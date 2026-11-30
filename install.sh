#!/usr/bin/env bash
# memkit 安装脚本（Windows Git Bash / Linux / macOS 通用）
# 作用：把 memkit 安装到指定根目录，注册 MCP server 到 Claude Code，并生成 WorkBuddy Skill 指路块。
# 幂等：重复执行只覆盖脚本本体与配置模板，不动已有记忆数据。
# 回滚：删除安装目录即可；MCP 注册项可用 `claude mcp remove memkit -s user` 撤销。
set -euo pipefail

SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="${MEMKIT_ROOT:-$HOME/.memkit}"
PY="${PYTHON:-python}"
REGISTER_CC="${REGISTER_CC:-1}"

say() { printf '%s\n' "$*"; }

command -v "$PY" >/dev/null 2>&1 || { say "ERROR: 找不到 python，请设置 PYTHON=<绝对路径>"; exit 1; }
"$PY" -c "import sqlite3;c=sqlite3.connect(':memory:');c.execute('create virtual table t using fts5(a)')" \
  || { say "ERROR: 当前 Python 的 SQLite 不带 FTS5，无法使用"; exit 1; }

mkdir -p "$ROOT/memories" "$ROOT/.index" "$ROOT/.audit" "$ROOT/.trash"
say "安装根目录: $ROOT"

# 1) 脚本本体（不覆盖已有记忆数据）
cp -f "$SRC_DIR/memkit.py" "$ROOT/memkit.py"
say "已写入 $ROOT/memkit.py"
# connect.py 是文件通道的入口，必须一起装，否则 connect.py file 与 selftest 的 12g/12h 都不可用
cp -f "$SRC_DIR/connect.py" "$ROOT/connect.py"
say "已写入 $ROOT/connect.py"

# 2) 配置（只在缺失时写入，避免覆盖用户调参）
if [ -f "$ROOT/memkit.json" ]; then
  say "配置已存在，跳过: $ROOT/memkit.json"
else
  cp -f "$SRC_DIR/memkit.json" "$ROOT/memkit.json"
  say "已写入配置: $ROOT/memkit.json"
fi

# 3) 自检
"$PY" "$ROOT/memkit.py" selftest

# 4) 初始化索引 + MEMORY.md
"$PY" "$ROOT/memkit.py" --root "$ROOT" index

# 5) 可选：注册到 Claude Code（user 作用域，全局可用）
if [ "$REGISTER_CC" = "1" ] && command -v claude >/dev/null 2>&1; then
  if claude mcp list 2>/dev/null | grep -q "memkit"; then
    say "Claude Code 已存在 memkit MCP 注册，跳过"
  else
    claude mcp add memkit -s user -- "$PY" "$ROOT/memkit.py" --root "$ROOT" mcp \
      && say "已注册 Claude Code MCP (user scope)" \
      || say "WARN: Claude Code MCP 注册失败，请手动执行上面的 claude mcp add"
  fi
else
  say "跳过 Claude Code 注册（未安装 claude CLI 或 REGISTER_CC=0）"
  say "  手动注册: claude mcp add memkit -s user -- $PY $ROOT/memkit.py --root $ROOT mcp"
fi

# 6) 生成静态注入块（文件通道：不支持 MCP 的宿主读这个就够）
"$PY" "$ROOT/memkit.py" --root "$ROOT" brief --static --out "$ROOT/INJECT.md"
say "已生成静态注入块: $ROOT/INJECT.md"

# 7) 生成 WorkBuddy 指路块（贴到 Skill 或 AGENTS.md 即可）
cat > "$ROOT/workbuddy-snippet.md" <<'SNIP'
## 跨会话记忆（memkit）

记忆库根目录见 `MEMKIT_ROOT`（默认 `~/.memkit`），`MEMORY.md` 是索引，一记忆一文件在 `memories/<type>/`。
`INJECT.md` 是静态渲染视图（只读）。

**通道选择**：能用 MCP 就用 MCP（可写可检索）；不能就用 `INJECT.md`（只读，写入走 CLI）。

**工作纪律**
1. 回答涉及历史决策/踩坑/环境事实前 → 先 `memory_search`，不足再 `memory_search` 换词，仍不足就明说「记忆不足」，不要编。
2. 只有被最终答案**实际采用**的记忆才调 `memory_adopt`；检索命中不算（避免记忆污染）。
3. 遇到新决策/根因/被否方案 → `memory_write`，`description` 写一行可检索摘要。
4. 用 MCP 三工具 `memory_search` / `memory_read` / `memory_write`，不要直接改 `MEMORY.md`（会被覆盖）。
SNIP
say "已生成 WorkBuddy 指路块: $ROOT/workbuddy-snippet.md"

say ""
say "完成。验证:"
say "  $PY $ROOT/memkit.py --root $ROOT add --name demo --description '测试' --body '内容'"
say "  $PY $ROOT/memkit.py --root $ROOT search '测试'"
say "  $PY $ROOT/memkit.py --root $ROOT doctor"
say ""
say "两条注入通道:"
say "  MCP 通道（可读可写）: python connect.py install <host> --apply"
say "  文件通道（只读）   : python connect.py file ./AGENTS.md '查询词' --apply"
say "                       （并入标记块，保留文件里的人工内容；已存在则只刷新该块）"
say ""
say "注意: 静态块会随写记忆自动刷新；doctor 会报 static stale 若二者不同步。"

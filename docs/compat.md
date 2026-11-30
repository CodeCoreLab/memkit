# memkit 兼容性说明

> 回答一个问题：**memkit 是不是 AI 工具通用兼容？**
> 结论：**协议层通用，宿主层需要各自登记一次，功能层取决于宿主是否把工具暴露给模型。**
> 三层的验证等级不同，本节逐层标注。

---

## 0. 一句话结论 + 证据等级

**没有任何单一形态（纯插件 / 纯 MCP / 纯文件）能覆盖全部平台。** memkit 采用分层可降级：MCP 主、文件备、CLI 兜底、插件明确不做。

| 层 / 通道 | 是否通用 | 验证等级 |
|---|---|---|
| **协议层**（MCP JSON-RPC 2.0 over stdio） | 通用。实现了 3 个协议版本协商 + 通知不回应 + 错误隔离 | ✅ **实跑验证**（`selftest` 第 14 项拉起子进程真握手） |
| **① MCP 通道**（读+写+检索+采用） | 有 MCP 的宿主均可用，一次实现即通用 | ✅ **实跑验证** |
| **② 文件通道**（只读注入块） | 100%，有文件系统即可 | ✅ **实跑验证**（`selftest` 12b-12h） |
| **③ CLI 通道**（全能力） | 100%，能执行进程即可 | ✅ **实跑验证** |
| **④ 插件通道** | — | ❌ **明确不做**（见 §0.2） |
| **宿主层**（13 个工具的配置位置与键名差异） | 需逐宿主登记一次，`connect.py` 已内置 | 🟡 **代码已实现，本机仅 6 个宿主实测检测到** |
| **功能层**（模型是否真去调） | 取决于宿主的工具调用能力与是否信任该 server | 🟡 **本机 WorkBuddy / Claude Code 概念验证通过，其余未测** |
| **格式层**（记忆文件是否跨工具可读） | 通用。纯 Markdown + frontmatter，任何文本工具可读 | ✅ **实跑验证** |

### 0.1 为什么必须多通道

| 只做这一种 | 会怎样 |
|---|---|
| 只做插件 | 通用性最差。插件 API 各家私有，N 个宿主 N 套实现，且随宿主版本飘。12 个 dsh 记忆插件在 WorkBuddy 全部加载不了即是实证 |
| 只做 MCP | 遇不支持 MCP 的宿主直接失效；支持但模型不调工具时也没有降级手段 |
| 只做文件 | 能读不能治：无法判重、无法解决冲突、无法"采用才强化"、无法控注入预算 |

### 0.2 为什么明确不做插件通道

插件能力越深，越出不了自家生态。这不是取舍，是因果——上次横向比较的 12 个 dsh 插件里，功能最强的几个恰恰是迁移成本最高的。memkit 选择把深度让给协议与格式，不做单宿主深度集成。

### 0.3 通道选择速查

| 宿主情况 | 主通道 | 降级 |
|---|---|---|
| 主流（WorkBuddy / Claude Code / Cursor / Codex…） | ① MCP | ② 文件 |
| 支持 MCP 但模型不调工具 | ② 文件注入 + MCP 并存 | ③ CLI |
| 不支持 MCP 的编辑器 / 老版本 / 封闭平台 | ② 文件（只读） | ③ CLI 手动 |
| 无文件系统的宿主（部分云 Agent） | ③ CLI | 明确不支持 |

对应落命令：

```bash
# ① MCP
python connect.py install <host> --apply

# ② 文件（并入项目文档，保留人工内容，幂等可刷新）
python connect.py file ./AGENTS.md "查询词" --apply

# ③ CLI
python ~/.memkit/memkit.py --root ~/.memkit search "查询词"
```

**关于 HTTP 通道：不做。** 理由：MCP 已用 stdio 执行进程，"无文件系统"是极边缘场景；新增 HTTP 要引入端口占用、并发、生命周期管理，为不存在的需求加抽象。若将来真有此需求，从 CLI 包一层即可，不预先建。

---

## 1. 协议层：为什么说通用

### 1.1 实现的 MCP 方法

| 方法 | 实现 | 说明 |
|---|---|---|
| `initialize` | ✅ | 返回 `protocolVersion` / `capabilities` / `serverInfo` / `instructions` |
| `notifications/initialized` | ✅ | 通知不回应（JSON-RPC 规定） |
| `tools/list` | ✅ | 返回 6 个工具 |
| `tools/call` | ✅ | 未知工具/异常返回 `isError: true`，**不终止进程** |
| `ping` | ✅ | 保活 |
| `resources/list` | ✅ 空列表 | 声明"没有资源"而非报错 |
| `resources/templates/list` | ✅ 空列表 | 同上 |
| `prompts/list` | ✅ 空列表 | 同上 |
| `logging/setLevel` | ✅ 空响应 | 接受但不做分级日志 |

**为什么要把空实现都写上**：很多客户端在 `initialize` 后会顺手 `resources/list` 探一下。返回 `Method not found` 会被部分客户端当成 server 不健康直接断连。空列表是"我没有这类能力"，语义正确且不触发降级。

### 1.2 协议版本协商

```python
MCP_PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")

def _pick_protocol(client_ver: str | None) -> str:
    """协商：客户端给了就回它（同一大版本内向后兼容），否则回当前默认。"""
    if client_ver in MCP_PROTOCOLS:
        return client_ver
    return MCP_PROTOCOLS[0]
```

行为：

| 客户端声明 | 服务端回应 | 结果 |
|---|---|---|
| `2025-06-18` | `2025-06-18` | 一致 |
| `2025-03-26` | `2025-03-26` | 降级到客户端版本，正常通信 |
| `2024-11-05` | `2024-11-05` | 同上 |
| 未声明 / 未知版本 | `2025-06-18` | 用当前默认，客户端自行决定是否接受 |

> 未声明的未知版本**不回错误**。理由：MCP 规范允许服务端回自己支持的最高版本，客户端若不接受会自行断开；主动报错反而让"客户端版本号更新但协议兼容"的场景无谓失败。

### 1.3 通知与错误隔离

两个曾导致真实故障的点，已修：

| 问题 | 错误做法 | memkit 做法 |
|---|---|---|
| 收到通知（无 `id`） | 也回一条响应 → 客户端收到 `id: null` 的意外帧，部分实现直接报协议错 | `is_notification = rid is None` → 静默不响应 |
| 未知工具 / 工具内异常 | 打印到 stderr 或 `sys.exit` → 进程死亡，客户端认为 server 崩溃 | 回 `{"isError": true, "content": [...]}` → 会话存活，模型能看到错误并改调法 |

`selftest` 第 14 项用一个真实子进程覆盖了上述全部路径：

```
initialize(2025-03-26) → 版本回显校验
tools/list            → 工具数与名称校验
tools/call memory_write → 真写入校验
tools/call no_such_tool → isError: true 且进程未退出
resources/list        → 空列表不报错
ping                  → 响应
退出码                → 0
```

**故障注入对照**：把 `_pick_protocol` 改成恒返回默认版本，该断言必须 FAIL（已实测会 FAIL）。这是防止测试自证循环。

---

## 2. 宿主层：13 个工具的真实差异

`connect.py` 内置。差异不在协议，全在**配置文件位置**和**键名**。

| 宿主 | 类型 | 配置位置 | 顶层键 | 特别注意 |
|---|---|---|---|---|
| Claude Code | CLI | 交给 `claude mcp add` | — | `-s user` 全局 / `-s project` 写 `.mcp.json`（会进版本控制） |
| Claude Desktop | JSON | `%APPDATA%/Claude/claude_desktop_config.json`（Win）<br>`~/Library/Application Support/Claude/…`（macOS）<br>`~/.config/Claude/…`（Linux） | `mcpServers` | **必须完全退出进程**再启动，关窗口不算 |
| Codex CLI | TOML | `~/.codex/config.toml` | `[mcp_servers.memkit]` | TOML 追加式，无文件自动创建 |
| Cursor | JSON | `~/.cursor/mcp.json` | `mcpServers` | 也支持项目级 `.cursor/mcp.json` |
| VS Code (Copilot) | JSON | `~/.vscode/mcp.json` | **`servers`** | ⚠️ **不是** `mcpServers`，写错静默不生效 |
| Windsurf | JSON | `~/.codeium/windsurf/mcp_config.json` | `mcpServers` | **只认**这一条路径，别放别处 |
| Cline | JSON | `~/.cline/cline_mcp_settings.json` | `mcpServers` | VS Code 扩展 |
| Continue | JSON | `~/.continue/config.json` | `mcpServers` | 老版本用 `experimental.modelContextProtocolServers` |
| Gemini CLI | JSON | `~/.gemini/settings.json` | `mcpServers` | — |
| Qwen Code | JSON | `~/.qwen/settings.json` | `mcpServers` | — |
| OpenCode | JSON | `~/.config/opencode/opencode.json` | **`mcp`** | 条目要 `type: "local"` + `command` **数组**（不是字符串） |
| WorkBuddy | JSON | `~/.workbuddy/mcp.json` | `mcpServers` | 写入后**必须**到连接器管理页点「信任」 |
| DSH | JSON | `~/.dsh/mcp.json` | `mcpServers` | MCP 桥；与 Cordis 原生插件不冲突 |

### 2.1 三个形状差异（最容易踩）

```jsonc
// 标准形状（绝大多数）
"memkit": { "command": "python", "args": ["...", "mcp"] }

// OpenCode：command 是数组，且要 type
"memkit": { "type": "local", "command": ["python", "...", "mcp"], "enabled": true }

// VS Code：顶层键是 servers
{ "servers": { "memkit": { "command": "python", "args": ["...", "mcp"] } } }
```

### 2.2 关于"未实测"的诚实标注

本机 `python connect.py list` 实测检测到 6 个宿主存在：

```
已检测到本机存在: claude-desktop, codex, windsurf, opencode, workbuddy, dsh
```

其余 7 个（claude-code / cursor / vscode / cline / continue / gemini / qwen）**配置路径按官方文档实现，本机无对应宿主故未做落盘验证**。用法相同，首次接入后请跑 `python connect.py verify` 确认真通。

---

## 3. 功能层：写进去 ≠ 模型会用

这是最容易被忽略的一层，也是决定 memkit 实际价值的一层。

### 3.1 三个必要条件

| 条件 | 不满足的表现 |
|---|---|
| ① server 被宿主加载且被信任 | 工具不出现在模型可见列表里（WorkBuddy 尤其：不点「信任」就是没装） |
| ② 宿主的模型真会调工具 | 工具在列表里，但模型整轮都不调 → 记忆库长期空白 |
| ③ 有行为约束提示 | 模型偶尔调，但检索到不用、用到不写、写完不改状态 |

条件 ③ 是纯提示工程，`install.sh` 生成的 `workbuddy-snippet.md` 就是干这个。**别指望模型自己悟出来该先搜记忆**——绝大多数宿主默认行为是"先猜，猜不到再搜"，而记忆的价值恰恰在于它猜不到的那些本地事实。

### 3.2 各宿主的功能层实测状态

| 宿主 | 加载 | 模型主动调用 | 备注 |
|---|---|---|---|
| WorkBuddy | ✅ 验证 | ✅ 概念验证通过 | 需人工点「信任」；配合 snippet 效果稳定 |
| Claude Code | ✅ 验证 | ✅ 概念验证通过 | `claude mcp list` 可见即加载成功 |
| 其余 11 个 | 🟡 配置已生成 | ❓ 未测 | 协议一致，理论上限相同 |

### 3.3 一个必须接受的现实

即使全部条件满足，**记忆召回质量取决于 `description` 写得怎么样**，不取决于工具多智能。`usage.md §3.3` 那条判据（"你未来会用哪些词查它，就把哪些词写进去"）比任何宿主差异都重要。

---

## 4. 格式层：为什么跨工具可读

记忆是纯 Markdown 一文件一条，格式照搬 Claude Code auto memory：

```markdown
---
name: swap-reclaim-3hosts
description: "3台Ubuntu服务器 swappiness=1 + 每日18:00回收swap"
type: pitfall
scope: general
status: verified
importance: 5
pinned: false
tags: [mongo, swap]
created: 2026-11-30T05:12:43Z
modified: 2026-11-30T05:12:43Z
adopted: 3
last_adopted: 2026-11-30T07:01:12Z
---

正文……

## 关联
- [[grafana-dup-db-trap]]
```

这意味着：

| 场景 | 可行性 |
|---|---|
| 用 VS Code 直接翻记忆库 | ✅ 就是文件夹 |
| 用 `grep` 全文搜 | ✅ |
| 用 git 做版本与多机同步 | ✅（排除 `.index/`） |
| 用 Obsidian / Logseq 打开 | ✅ frontmatter 是标准 YAML |
| 不装 memkit 也能读 | ✅ 只有写检索才需要 memkit |
| 迁移到别的记忆工具 | ✅ 批量解析 frontmatter 即可 |

`.index/memkit.db` 是**派生缓存**，删了自动重建。所以"记忆库能否被别的工具接手"的答案永远是能——事实源没有私有格式。

---

## 5. 与其他记忆插件的关系（兼容性视角）

这是横向比较里的关键结论，重述于此：

| 插件 | 能否在 WorkBuddy 用 | 原因 |
|---|---|---|
| 12 个 DSH Cordis 插件<br>(prime-memory / meow / memory / Mem0 / plugin-memory / mimo-context / tidal / fish / StrataGate / auto-memory / chronicle / hindsight) | ❌ | Cordis 插件机制是 DSH 私有的，WorkBuddy / Claude Code 没有对应加载面 |
| 其中 `dsh-auto-memory` | 🟡 间接 | 产出格式与 memkit 相同（一文件一条 + frontmatter + `MEMORY.md`），**记忆文件可被 memkit 直接读** |
| 其中 `dsh-chronicle` | 🟡 间接 | 纯 Markdown vault，可读；但其"规则导出"逻辑不可用 |
| memkit | ✅ | MCP 是三家（WorkBuddy / Claude Code / DSH）**共同支持**的唯一扩展面 |

**这不是说那些插件不好**——它们在 DSH 内做得更深（自动蒸馏、L0-L3 分层、MemBench 评测）。问题是**它们的产物出不了 DSH**。memkit 的定位就是补这个缺口：算法不如人，但跨端。

### 5.1 能否共存

可以，但要守一条：

> **同一批事实只能有一个写入方。**

否则会出现"A 工具写了 IP 1.0，B 工具写了 IP 2.0，两份都 verified"的僵尸记忆，而任何检索都没法判断哪个对。选一个当主力（建议 memkit 当跨端主库），其余只读。

---

## 6. 不做什么（明确边界）

| 不做 | 后果 | 替代方案 |
|---|---|---|
| 向量 / embedding 检索 | 语义近似靠 bigram + IDF，同义不同词可能召不回 | 在 `description` 里把同义词都写上；或自行在外层加 embedding |
| 自动会话抽取 | `mode: llm` 也需宿主主动调 `ingest` | 在 snippet 里明确要求"遇到新决策就写" |
| 跨机自动同步 | 多机各一份 | git / rsync（`.index/` 排除） |
| 多用户隔离 | 单人单库 | 多人请各建 root |
| Web UI | 只有 CLI + MCP | 用编辑器直接翻 Markdown |
| 中文分词 | bigram，会有"停车/车站"类误报 | 换 jieba 需原生依赖，与零依赖目标冲突，不做 |
| 平台私有插件形态 | 只支持 MCP 的宿主可用 | — |

---

## 7. 兼容性验证清单（接入新宿主时按此跑）

```bash
# 1) 协议层：先证明本体没坏
python ~/.memkit/memkit.py selftest        # 必须 24/24

# 2) 配置层：只演练，不落盘
python connect.py show <host>              # 看将写入什么
python connect.py install <host>           # dry-run

# 3) 落盘（确认无误后）
python connect.py install <host> --apply   # 自动备份原文件

# 4) 握手层：真起进程验证
python connect.py verify

# 5) 功能层：手动让模型做一次
#    让模型回答一个只有记忆库知道的问题
#    期望：它先调 memory_search，再回答
```

第 5 步失败的排查顺序见 `troubleshooting.md §4`。

---

## 8. 版本与协议兼容性声明

| 项 | 范围 |
|---|---|
| memkit 版本 | 0.2.0 |
| MCP 协议 | 实现 `2025-06-18` / `2025-03-26` / `2024-11-05` 三版协商 |
| Python | ≥ 3.10（用到 `str | None` 联合类型与 `match` 外的现代语法） |
| SQLite | 需 FTS5 编译进 `sqlite3` 模块（官方 CPython 安装包默认带） |
| 操作系统 | Windows / Linux / macOS 全平台（纯标准库，无平台特定代码） |
| 第三方向 | **零** |

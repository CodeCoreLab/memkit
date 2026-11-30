# 插件安装与踩坑规避清单（prime-memory + chronicle）

> 前提假设：本机已安装 `dsh` CLI。若未装，先 `npx -y @deepseek-ai/dsh --version` 确认版本，再决定是否投入。
> 全部命令在 DSH 的 profile 语境下执行，`web` 换你实际用的 profile（桌面端一般为 `desktop`）。

---

## 0. 装之前先确认三件事

```bash
# 1) 宿主版本（决定哪些插件能用）
dsh --version

# 2) 当前 profile 名与配置
dsh --profile web --dump-config | head -30

# 3) 备份 profile（务必，改错了能回）
cp -a ~/.dsh/profiles/web ~/.dsh/profiles/web.bak.$(date +%Y%m%d%H%M)
```

**版本对照（2026-11-30）**

| 插件 | 版本约束 | 你的版本若不符 |
|---|---|---|
| dsh-prime-memory | `engines.dsh >=0.1.0-rc.2 <0.3.0-0`，Node ≥22.16.0，`@deepseek-ai/cordis ^4.0.1` | 0.3.x 上不可用 |
| dsh-chronicle | 未见硬版本号，适配当前主线 | 基本无阻 |
| StrataGate | **明确不支持 0.3.x** | 0.3.x 直接跳过 |
| dsh-mimo-context | **必须 0.2.2-rc.1+ 的 0.2.x** | 0.3.x 不可用 |
| dsh-plugin-memory | 0.19.2+ 才兼容 0.2.2-rc.2+ | 更低版本会导致**无法新建会话** |

---

## 1. 安装 dsh-prime-memory

```bash
dsh plugin --profile web add dsh-prime-memory
dsh --profile web --dump-config | grep -n "dsh-prime-memory"
dsh web   # 重启宿主，设置页才会出现「记忆」
```

**验收（三步都要过）**

| # | 检查 | 期望 |
|---|---|---|
| 1 | 会话流中是否出现「上下文注入 · memory」行 | 有 |
| 2 | `ls ~/.dsh/memory/` | 出现 `conversations/`、`records/`、`scenes/`、`memory.db` |
| 3 | 设置 → 记忆 → 成本 | 有 token 记录 |

⚠️ **新库不立刻生效**：首轮从 1 条爬坡，要**攒够 6 条新消息或闲置 300 秒**才抽 L1。别刚装完就问"怎么没反应"。

### 三个已知坑

| 坑 | 现象 | 处置 |
|---|---|---|
| **配置包进 `insert:`** | 重启报 `duplicate loader entry id`，**起不来** | 改成顶层裸 patch：<br>`- id: dsh-memory`<br>`  name: dsh-prime-memory`<br>`  config: {...}`<br>（同一 id 与 bundle 层冲突会追加成重复 loader entry） |
| **蒸馏被网关掐断** | 日志 `llm aborted`，插件侧 120s 超时轮不到 | 网关约 20s 首包就断。配 `llm.fallbacks` 或把**快路由排链首**；仅调插件 `llm.timeoutMs` 无用 |
| **装完以为立刻生效** | 无注入行 | 见上，先跑几轮真实对话再判断 |

### 建议配置（贴合你的场景）

```yaml
# ~/.dsh/profiles/web/cordis.patch.yml —— 注意：顶层裸 patch，不要包 insert:
- id: dsh-memory
  name: dsh-prime-memory
  config:
    # L1 抽取走便宜快路由，L3 画像才用强模型（省 token 且不易被网关掐）
    llm:
      timeoutMs: 60000
      layerRoutes:
        l1:
          - provider: <你的快路由>
            model: <便宜快模型>
            reasoningEffort: low
        l3:
          - provider: <你的强路由>
            model: <强模型>
            reasoningEffort: high
    # 检索：先纯本地（FTS），确认价值后再开本地 embedding
    embedding:
      source: off        # off | remote | local
    # 安全：敏感会话用输入栏「记忆·只写」档，不注入
```

**建议**：先 `embedding.source: off` 跑一周，看注入的 5 条是否够用；不够再切 `local`（ONNX 量化，~100-200MB 按需下载，跑独立 worker 线程不冻宿主）。

---

## 2. 安装 dsh-chronicle

```bash
dsh plugin --profile web add dsh-chronicle
```

⚠️ **`add` 只装不启用**。装完必须去 **设置 → 插件** 手动打开，否则 `chronicle_*` 工具全部消失（表现为"装着但工具全没了"）。然后重启该 profile 进程。

**验收**

| # | 检查 | 期望 |
|---|---|---|
| 1 | 会话里问「chronicle 装好了吗」 | 模型调 `chronicle_ping`，输出含版本/数据目录/产物目录/宿主服务就绪 |
| 2 | `ls ~/dsh-chronicle-vault/` | 出现 `chronicle/`、`entities/`、`graph/`、`facts/`、`MEMORY.md` |
| 3 | `ls ~/.dsh/dsh-chronicle/` | 原始事件 JSONL、状态、纲要缓存 |

**两个目录别搞混（删错后果不同）**

| 目录 | 内容 | 删了会怎样 |
|---|---|---|
| `~/.dsh/dsh-chronicle/` | 原始事件 JSONL、状态、缓存 | **不可重建** |
| `~/dsh-chronicle-vault/` | 周文件、实体页、事实页、规则导出 | 可重跑 |

**常驻成本**：系统提示注入一行摘要，预算 80 字符。不想常驻：配置 `injectLine: false`。

---

## 3. 与 WorkBuddy 打通（关键一步）

prime-memory 的数据在 `~/.dsh/memory/`，chronicle 的产物在 `~/dsh-chronicle-vault/` —— 两者 WorkBuddy 都不会自动注入。打通方式二选一：

**方式 A（推荐，零开发）**：把 chronicle vault 作为**资料库/知识库**挂进 WorkBuddy，用时手动检索。
- 优点：立即生效；产物是纯 Markdown，天然可读
- 缺点：需要手动触发，不是自动注入

**方式 B（一次开发，长期收益）**：用 `memkit`（本目录同级）作为统一记忆层，DSH 侧记忆定期导出为 memkit 格式，WorkBuddy/Claude Code 通过 MCP 读写同一份。
- 优点：真正单一事实源
- 缺点：需要维护导出管道（约 30 行脚本）

---

## 4. 明确不装（及原因）

| 插件 | 不装原因 |
|---|---|
| dsh-fish-memory | **按会话分文件**，跨会话不共享（`~/.dsh/fish-memory/<sid>.json`）；许可 NOASSERTION |
| dsh-mimo-context | 是上下文压缩器不是记忆系统；License "Other"；强绑 0.2.2-rc.1+；替换整个可见窗口风险高 |
| DSH-Mem0（Platform） | 数据出本机；OSS 需自备 embedding + 抽取模型，peer 标 Unverified |
| dsh-tidal-memory | ★1、收录 9 天、Release 三包安装、升级需退宿主+全量备份 |
| StrataGate | 设计最好但**不支持 DSH 0.3.x**；且不覆盖 Claude Code/WorkBuddy |
| dsh-plugin-memory | 记忆靠模型主动写、无自动抽取；0.19.2 前版本会导致**无法新建会话**（报错藏在串行监听器里，极难定位） |

---

## 5. 只装一个主力（重要）

多个记忆插件同时启用会**重复注入 + 互相干扰**（同一事实被多个插件各注入一次，白烧 token 且可能矛盾）。

- **主力只能 1 个**：`dsh-prime-memory`
- `dsh-chronicle` 可以共存，因为它明确**不做语义记忆、不做向量检索**，只在面板/工具按需查，不参与自动注入竞争

---

## 6. 回滚

```bash
# 卸载插件（数据保留）
dsh plugin --profile web remove dsh-prime-memory
dsh plugin --profile web remove dsh-chronicle
dsh web

# 彻底还原 profile
rm -rf ~/.dsh/profiles/web
mv ~/.dsh/profiles/web.bak.YYYYMMDDHHMM ~/.dsh/profiles/web

# 数据清理（确认不再需要再执行）
# ⚠️ 以下为破坏性操作，执行前先备份
# rm -rf ~/.dsh/memory/            # prime-memory 数据
# rm -rf ~/.dsh/dsh-chronicle/     # chronicle 原始事件（不可重建）
# rm -rf ~/dsh-chronicle-vault/    # chronicle 产物（可重跑）
```

---

## 7. 验收记录表（装完填）

| 项 | 命令/位置 | 结果 | 备注 |
|---|---|---|---|
| 宿主版本 | `dsh --version` | | 需 ≥0.2.0-rc.1 且 <0.3.0 |
| profile 已备份 | `ls ~/.dsh/profiles/*.bak.*` | | |
| prime-memory 已装 | `dsh --profile web --dump-config \| grep dsh-prime-memory` | | |
| 注入行出现 | 会话流 | | 需跑够 6 条消息或闲置 300s |
| 数据目录 | `ls ~/.dsh/memory/` | | |
| 成本页有记录 | 设置 → 记忆 → 成本 | | |
| chronicle 已启用 | 设置 → 插件 | | `add` 不等于启用 |
| chronicle_ping | 会话里问 | | |
| vault 产物 | `ls ~/dsh-chronicle-vault/` | | |
| WorkBuddy 打通方式 | A 或 B | | |

---

_本文所有版本约束与坑点均来自各插件官方 README / 插件市场条目（2026-11-30 核对）。执行前请再核一次 `dsh --version`，版本漂移会让约束失效。_

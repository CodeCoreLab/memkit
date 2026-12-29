# Changelog

本项目遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，版本号语义化。

## [0.4.1] - 2026-12-29

### 新增
- 新增星码台签名自动更新安装包与 GitHub 托管编译流程（`autoupdate-release.yml`）
- 发行包含托盘更新器 `StarCodeDevUpdater.exe` 与命令行/MCP 透传入口 `memkit.exe`（无参数启动托盘更新，带参数直通 `memkit-app.exe`）

### 安全
- 更新清单采用 Ed25519 签名 + SHA-256 校验，私钥仅存于 GitHub Secrets

## [0.4.0] — 2026-11-30

全面排查重构：**所有记忆内容变更自动触发刷新，彻底移除对手动刷新的依赖**；修复 5 个正确性缺陷、2 个一致性缺口，补删除通道，自检 38 → 52 项（故障注入 4 → 7 组）。

### Added

- **`delete` / `memory_delete`** —— 删除记忆（移入 `.trash/` 软删除，带时间戳前缀）
  - `get`/`INJECT.md`/`MEMORY.md`/索引四处同步消失，**自动刷新**，幂等（不存在返回 0）
  - 补齐 CRUD 闭环；此前 `trash_dir` 建了目录但无任何删除路径（死代码）
- **`Store.ensure_fresh()`** —— 派生视图（SQLite 索引 / `MEMORY.md` / `INJECT.md`）与 `memories/` 对齐
  - 工具自身写入即时对齐；**外部手改/删除文件**由下一次读入口（search/brief/list/read/CLI/MCP 调用）自愈
  - 检测：mtime 看"改没改" + `meta.file_count` 看"删没删"（文件消失不改 mtime，只靠 mtime 会漏）
  - `doctor`/`stats` 例外不自愈——它们要如实报告过期现场
- `doctor` 新增：坏文件 `unreadable`、`MEMORY.md stale/missing` 两类问题可见
- 自检新增 15–22 共 14 项（含 3 组故障注入），覆盖本轮全部修复点

### Fixed

- **改 type 留孤儿文件**（死条件恒假）
  - 现象：`save()` 里 `p.parent.name != m.type` 判断的对象是新路径自身，恒为假 → 旧目录副本永远不删
  - 后果：同名记忆两份 → `all_memories` 双份、`MEMORY.md` 重复、检索重复、索引主键后写覆盖
  - 修复：`_drop_stale_type_copies()` 按旧路径 glob 清理（自愈：下次 save 清掉存量孤儿）
- **冲突命名覆盖已有记忆**（数据丢失）
  - 现象：ingest 冲突分支固定用 `-v2`/`-new`，第三次冲突直接覆盖已存在的 `coll-new`
  - 修复：`_unique_name()` 递增找空位（-v2、-v3…）
- **ingest 合并判定张冠李戴**
  - 现象：`find_similar` 返回的最佳匹配 `sim` 与同名旧条目 `existing` 不是同一个时，用 `sim` 的相似度决定是否**合并进 `existing`** → 把别人的内容写进同名旧条目
  - 修复：相似度一律对"同名旧条目"算（`self_sim`）；命中他人时报 `conflicts_with` 并**不改动**同名旧条目
- **全空白 description 崩溃**：`strip().splitlines()[0]` 对空白串越界（IndexError）→ 改安全首行提取
- **索引库损坏即不可用**：坏 SQLite 文件让每次读写都抛 `DatabaseError`
  - 修复：`rebuild_index` 自愈（删坏库重建）；`_conn()` 失败路径先 `close()`（不关则 Windows 下 unlink 报 WinError 32 锁文件）

### Changed

- **`all_memories()` 返回 list 并记录 `parse_errors`**：坏文件不再静默消失，由 `doctor` 报 `unreadable`
- **`brief()` 单次扫描**（原 pinned/rules/profile 三路各扫一遍全库）
- **批量 `ingest`/`adopt` 收尾一次性刷新派生视图**（原逐条全量重写 MEMORY.md/INJECT.md，O(N²)）
- **`memory_read`/`get` 拒绝路径分隔符名字**（`/`、`\`、`..`）——信任边界输入校验
- **`from_markdown` 数字字段容错**：坏 `importance`/`adopted` 降级默认值，不让整条记忆报废
- **MCP `send()` 吞 OSError**：客户端断开不再双错抛出主循环
- **移除死配置 `recall_timeout_ms`**（从未生效的旋钮）与死导入 `shutil`
- `VERSION` 0.3.1 → 0.4.0

### 已知边界

- 跨进程同时 `adopt` 同一记忆：计数 last-write-wins（单用户本地工具，不为此加跨进程锁）
- `save()` 同秒内 `modified` 时间戳粒度为秒；排序用的是半衰期天级衰减，不受影响
- 外部删除靠 `meta.file_count` 对账暴露；若坏文件长期存在会让计数常不等 → 每次检索重建索引（降级为性能问题，`doctor` 会报 `unreadable`）

## [0.3.1] — 2026-11-30

修静态通道的**静默过期**缺陷，并补齐文件通道的零手工接入。

### Added

- **`connect.py file <目标.md> [query] [--apply]`** —— 把只读注入块以**标记块**形式并入项目文档
  - 定界标记 `<!-- memkit:static:BEGIN/END -->`，只替换标记内那一段
  - **标记外的人工内容一律不动**（目标是用户的 `AGENTS.md` / `CLAUDE.md`，整覆盖等于删人家文件）
  - 幂等：首次 `appended`，重复 `refreshed`，标记恒为一对
  - 默认 dry-run，`--apply` 才写；写前自动备份
- `doctor` 新增静态通道新鲜度检查：`INJECT.md` 落后于 `memories/` 时报 `static stale`

### Fixed

- **静态块静默过期**（本轮发现的最重要问题）
  - 现象：`INJECT.md` 只在 `install.sh` 与手动 `brief --static` 时生成；之后写记忆**不再更新**。宿主通过文件通道读到的是旧记忆，且**零报错、零提示**
  - 与项目既往失效模式同构：签名是"文件存在且可读"，语义已过期
  - 修复：`save()` 末尾调 `_refresh_static()` —— **存在才刷**（未启用文件通道的用户不被塞多余文件）
  - 已知天花板（`ponytail:` 已标注）：换 `--query` 渲染的注入块会被常驻层视图覆盖，需自行重新生成；升级路径为按 query 指纹分文件保存
- **`install.sh` 漏装 `connect.py`**（打包后才暴露）
  - 现象：从分发包安装后 `selftest` 报 12h 失败，源码目录下却通过
  - 根因：`install.sh` 只 `cp memkit.py`，而 12g/12h 要调 `connect.py`；工作区里有这文件所以本地看不出
  - 修复：一并安装 `connect.py`
  - 同时修两处断言健壮性：缺 `connect.py` 时给出**明确原因**而非含糊失败；注入锚点未命中时也直接报错（防止 `connect.py` 改了写法后 12h 静默失去意义）
  - 12h 里用 `symlink_to` 建 `memkit.py` 副本改为直接复制（Windows 建软链需特权）
- `connect.py` 一度把常量插到 `from __future__` 之前导致 `SyntaxError`，已移回 import 段

### Changed

- `selftest` 35 项（0.3.0 的 31 + 新增 12e/12f/12g/12h）
  - 12e 静态块随 `save` 自动刷新 · 12f 故障注入（关掉 `_refresh_static` 则 12e 必 FAIL）
  - 12g 文件通道保留人工内容 + 重复执行只刷新不重复追加 · 12h 故障注入（真改 `connect.py` 源码为整覆盖，验证 12g 会 FAIL）
- `install.sh` 尾段提示改为给出 `connect.py file` 的实际命令

---

## [0.3.0] — 2026-11-30

补齐文件通道，四通道架构定稿。

### Added

- **文件通道：`brief --static` / `--out`** —— 给不支持 MCP 的宿主用的只读注入块
  - `--static` 附加「本通道的读写边界」表，显式声明：读 ✅ / 写 ❌ 不可手改本文件 / 检索更多 ❌ / 强化 ❌，并给出对应 CLI 命令
  - `--out <路径>` 落盘，`-` 表示 stdout
  - 走 `atomic_write`，强制 UTF-8 + LF；实测输出无 BOM、无 CRLF、可解码
  - 设计动机：静态文件改了下一次生成即被覆盖，不声明边界会误导模型
- `install.sh` 第 6 步自动生成 `~/.memkit/INJECT.md`
- 四通道架构写进 `README.md §0`、`docs/compat.md §0`
- `docs/usage.md §6.5` 文件通道操作说明（含"必须用 `--out` 不用 shell 重定向"的原因）

### Changed

- `selftest` 26 → **31 项**，新增：
  - 12b 静态块含核心层与来源标记、声明写入不可用、指向 CLI/MCP 做强化
  - 12c 静态块核心层与动态 `brief` **同源**（不另造数据）
  - 12d 故障注入：让 `brief_static` 漏掉边界声明，12b 必须 FAIL（已实测 3 条同时失败）
- `install.sh` 尾段输出改为列出两条注入通道（MCP 可读写 / 文件只读）

---

## [0.2.0] — 2026-11-30

产品化与兼容性加固。两个真实缺陷（均为静默失效，零报错）在本版修掉。

### Added

- **`connect.py`** — 13 个 AI 工具宿主的 MCP 配置生成器
  - 覆盖 claude-code / claude-desktop / codex / cursor / vscode / windsurf / cline / continue / gemini / qwen / opencode / workbuddy / dsh
  - 处理三种配置形状差异：标准 `mcpServers` / VS Code 的 `servers` / OpenCode 的 `type:"local"` + command 数组
  - `install` **默认 dry-run**，必须显式 `--apply` 才写文件
  - `--apply` 前自动备份为 `<原文件>.bak.YYYYMMDDHHMMSS`
  - `verify` 真起子进程做 MCP 握手校验
  - `detect` 检测本机已存在的宿主
- **`build.py`** — 零依赖打包（zip / tar.gz / SHA256SUMS），`--check` 做发布前预检
- **`docs/usage.md`** — 操作使用手册（安装、配置、写入、检索、维护、接入、纪律）
- **`docs/compat.md`** — AI 工具通用兼容说明，协议层/宿主层/功能层/格式层分别标注验证等级
- **`docs/troubleshooting.md`** — 排障手册，含 13 节、报错索引表
- **`LICENSE`** — MIT
- MCP 协议版本协商，覆盖 `2025-06-18` / `2025-03-26` / `2024-11-05`
- MCP 空能力实现：`resources/list` / `resources/templates/list` / `prompts/list` / `logging/setLevel`
- `initialize` 返回 `instructions` 字段

### Fixed

- **脱敏吞掉中文后续正文**（静默丢数据）
  - 现象：`password=Abc12345xyz，后续说明` 脱敏后变成 `password=<redacted>`，整段后半句消失
  - 根因：值匹配用 `\S+`，中文标点与汉字不是 ASCII 空白，被一路吃掉
  - 修复：值边界显式排除 CJK 标点(U+3000-303F)、汉字(U+4E00-9FFF)、全角符号(U+FF00-FFEF)与常见句读符号
  - 回归：selftest 2b（断言正文保留）+ 2c（故障注入证明断言会失败）

- **bm25 钳平导致文本相关性失效**（静默排序退化）
  - 现象：分数只差元数据权重，与查询词无关；`rel` 恒为 1.0
  - 根因：FTS5 `bm25()` 返回**负值**（实测 ~-1.57e-06），`max(0.0, rank)` 钳成 0，`1/(1+0)=1.0`
  - 修复：取负还原 + 按结果集最大值归一 + 叠加 IDF 加权查询词覆盖度（权重 0.55/0.45）
  - 回归：selftest 13（**须 ≥6 条语料**，2 条时 IDF 无区分度会假通过）+ 13b（故障注入）

- **MCP 协议层三处兼容性缺陷**
  - 通知（无 `id`）也发响应 → 客户端收到 `id: null` 意外帧
  - 未知工具/工具异常直接终止进程 → 客户端判 server 崩溃
  - 客户端声明旧协议版本时不协商，回默认版本
  - 现均为：通知静默、错误回 `isError: true` 且会话存活、版本按客户端回显

- `--json` 原本只在根解析器，子命令内不可用；改为 `_parent` 解析器后全局与子命令均可
- `selftest` 计数器硬编码 `(12/12)` 与断言数不符；改为动态计数

- **`SHA256SUMS` 写成 CRLF 导致 Linux 校验全失败**
  - 现象：`sha256sum -c SHA256SUMS` 报 `'memkit-0.2.0.zip'$'\r': No such file or directory`，两个产物全 FAILED
  - 根因：`Path.write_text` 做平台换行翻译，Windows 上写 CRLF
  - 修复：`write_text(..., newline="\n")` 显式指定
  - 同时修 `build_tar` 缺 `VERSION` 文件（zip 有 tar 无，不一致）

- `build.py` 预检新增两道一致性校验，并各自通过故障注入验证有效：
  - CHANGELOG 必须含当前 `VERSION` 段
  - README 声明的 selftest 项数必须等于 `memkit.py` 中 `check()` 实际调用数
  - 删除 `preflight()` 中无效的空循环与未使用的 `_entry_bytes` / `EXCLUDE_PATTERNS`

### Changed

- `selftest` 从 12 项断言扩到 **26 项**，新增：
  - 2b/2c 脱敏边界回归 + 故障注入
  - 13/13b 排序主导性回归 + 故障注入
  - 14 MCP 子进程全链路测试（版本协商 / tools/list / tools/call 写入 / 未知工具 isError / resources/list / ping / 退出码）

### Security

- 写入路径单点过脱敏守卫，所有写入（CLI / `ingest` / MCP）共用同一函数
- `connect.py` 的 `install` 默认不落盘，且写前必备份、遇非法 JSON 拒绝改动而非覆盖

---

## [0.1.0] — 2026-11-30

首个可运行版本。

### Added

- `memkit.py` 单文件内核，零第三方依赖，Python 3.10+
- 记忆事实源：`memories/<type>/<name>.md`，一记忆一文件，YAML-ish frontmatter
- SQLite FTS5 派生索引，`.index/` 可删可自动重建
- 中文 bigram 分词（替代 jieba，换零原生依赖）
- 检索打分：BM25 + IDF 加权覆盖度 × 半衰期衰减 × importance × adopted × pinned × status，末端 MMR 去冗余（bigram Jaccard 替代向量）
- 七类记忆类型（`fact`/`decision`/`pitfall`/`scene`/`profile`/`rule`/`topic`），分类型半衰期
- 信任状态机 `candidate`/`verified`/`disputed`/`superseded`，采用 2 次自动升 verified
- `adopt` 采用才强化通道（检索命中不强化）
- 注入双预算：核心层 ≤2048 B（pinned/rule/profile），召回层 ≤4096 B，UTF-8 字节原子截断
- 判重与冲突：相似度 ≥0.85 合并，同名低相似度则旧条 `superseded` 并互链
- MCP stdio server，6 个工具：`memory_search` / `memory_read` / `memory_write` / `memory_adopt` / `memory_list` / `memory_brief`
- CLI：`add` / `ingest` / `search` / `read` / `list` / `adopt` / `brief` / `index` / `export-rules` / `doctor` / `stats` / `selftest` / `mcp`
- `install.sh` 幂等安装脚本，跨 Windows Git Bash / Linux / macOS
- 审计 `.audit/audit.jsonl`（不记正文与查询原文）
- `doctor` 一致性体检：索引行数、悬空链接、悬空引用
- `export-rules` 规则草案导出，默认排除 `scope: tool-self`
- 双运行档 `local` / `llm`，内核不含任何 LLM 调用代码

### Known limitations（设计决定，非缺陷）

- 无向量检索（无 embedding，语义近似靠 bigram + IDF）
- 无自动会话抽取（`llm` 档亦需宿主主动调 `ingest`）
- 无跨机同步（自行 git / rsync，`.index/` 排除）
- 无多用户隔离（单人单库）
- 无 Web UI（CLI + MCP）
- 不引入中文分词库（bigram 会有"停车/车站"类误报，换零原生依赖）

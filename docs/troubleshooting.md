# memkit 排障手册

> 只写实测过的错误。每条含：现象 → 判据 → 根因 → 修复。
> 修不了就直说，不编造。

---

## 速查表

| 现象 | 跳转 |
|---|---|
| `no such module: fts5` | §1 |
| 检索没结果 / 结果全是无关的 | §2 |
| 写入被"合并"了，新内容没进去 | §3 |
| AI 完全不调记忆工具 | §4 |
| AI 调了但记不住 / 不写 | §5 |
| `MEMORY.md` 手改后消失 | §6 |
| `doctor` 报 problems | §7 |
| `connect.py` 写入后工具没出现 | §8 |
| 中文被替换成 `<redacted>` 且吞了后半句 | §9（已修，0.2.0 起） |
| 分数都是 1.000 / 0.920 这种整齐值 | §10（已修，0.2.0 起） |
| `doctor` 报 `static stale` | §14 |
| 并入 `AGENTS.md` 后手工内容不见了 | §15 |

---

## 1. `no such module: fts5`

### 现象

```bash
$ python -c "import sqlite3;sqlite3.connect(':memory:').execute('create virtual table t using fts5(a)')"
sqlite3.OperationalError: no such module: fts5
```

或 `install.sh` 第一步就 `ERROR: 当前 Python 的 SQLite 不带 FTS5，无法使用`。

### 根因

memkit 的检索完全依赖 SQLite FTS5 虚拟表。编译 Python 时若 `sqlite3` 未带 FTS5 开关（`-DSQLITE_ENABLE_FTS5`），该模块不存在。

**不是 memkit 的 bug**，是解释器构建问题。

### 判据

```bash
python -c "import sqlite3;print(sqlite3.sqlite_version)"
```

- 版本 < 3.9 → FTS5 尚未引入，必须换解释器
- 版本 ≥ 3.9 但仍报 no module → 构建时被禁用，换解释器

### 修复

| 平台 | 做法 |
|---|---|
| Windows | 用官方 python.org 安装包（自带 FTS5）或 `winget install Python.Python.3.12`。**别用**某些精简版/嵌入式发行版 |
| Ubuntu/Debian | `sudo apt install python3` 官方源版本即可；`conda` 环境通常自带 |
| macOS | `brew install python@3.12` |
| pyenv 自编译 | `PYTHON_CONFIGURE_OPTS="--enable-loadable-sqlite-extensions" pyenv install 3.12.0`（并先 `brew install sqlite3`） |

验证通过的标准：上面的 `-c` 命令**无输出**且退出码 0。

---

## 2. 检索没结果 / 结果无关

### 2.1 完全没结果

```bash
$ python ~/.memkit/memkit.py search "某关键词"
（空输出）
```

按序排查：

| 步 | 命令 | 期望 | 不符则 |
|---|---|---|---|
| 1 | `python ~/.memkit/memkit.py stats` | `memories > 0` | 库是空的，先写记忆 |
| 2 | `python ~/.memkit/memkit.py list` | 有列表 | 同上 |
| 3 | `python ~/.memkit/memkit.py doctor` | `problems: []` | 索引坏了 → `index` 重建 |
| 4 | `python ~/.memkit/memkit.py --root <正确路径> search ...` | 有结果 | 多半 root 指错了 |

**最常见的两个原因**：

1. **root 指错**。默认 `~/.memkit`，但如果你 `MEMKIT_ROOT` 设过别的，CLI 不带 `--root` 会找另一个库。用 `stats` 看 `memories` 计数交叉验证。
2. **查询词与 `description` 无交集**。bigram 是字面匹配，不是语义匹配。"回收 swap"查不到 `description: 内存交换优化`，因为零重叠。

### 2.2 结果无关

bigram 检索的固有局限，不是 bug。

| 表现 | 原因 | 缓解 |
|---|---|---|
| "停车"命中"车站" | 中文 bigram 切分重叠 | 改 `description` 用更长更独特的词组 |
| 通用词把独有术语压住 | CJK 高频词 IDF 低但仍参与 BM25 | 已用 IDF 覆盖度（权重 0.45）抬高独有词；仍不够就在 `description` 里加英文术语 |
| 同义不同词查不到 | 无 embedding | 把同义词都写进 `description`，或用 `tags` |

### 2.3 分数都是 1.000

若**所有**查询的首条都是 1.000，这是正常的（归一化基准）。若**第二条及以后**分数整齐地只差元数据权重（比如 1.200 / 0.920 / 0.750，且与查询词无关），说明踩了 bm25 钳平缺陷——**0.2.0 已修**。判据见 §10。

---

## 3. 写入被"合并"，新内容没进去

### 现象

```bash
$ python ~/.memkit/memkit.py add --name foo --description "..." --body "新内容"
{"added": ["foo"], "duplicates": [{"name": "foo-v2", "similarity": 0.91, "merged": true}], ...}
```

或者：

```bash
{"added": [], "duplicates": [{"name": "existing-one", "similarity": 0.88}], ...}
```

### 三种回执的含义

| 回执 | 含义 | 你的内容在哪 |
|---|---|---|
| `added: [name]` | 新建成功 | 新文件 `memories/<type>/<name>.md` |
| `duplicates: [{name, merged: true}]` | 与**同名**记忆相似度达阈值 → **覆盖原 body** | 合并进原文件，`importance` 取两者较大值 |
| `duplicates: [{name}]`（无 merged） | 与**不同名**记忆高度相似 → **跳过** | 没写进去！原文件未改 |
| `superseded: [{old, new}]` | 同名但相似度低 → 判为冲突升级 | 旧条标 `superseded`，新条带 `-v2` 或 `-new` 后缀 |

第三种是最容易误判的：`added` 为空 + `duplicates` 有条目且无 `merged` = **内容被丢弃**。

### 判据

```bash
python ~/.memkit/memkit.py search "你写的内容里的独特词" --json
```

看命中的 `name`。如果命中的是别的名字，说明被判重了。

### 修复

| 想要什么 | 做法 |
|---|---|
| 确实不同，要并存 | 换一个明显不同的 `name`，并让 body 与已有条目差异更大 |
| 确实相关，要合并进去 | 先 `read` 原条，手工把内容整合后再 `add`（同名会覆盖） |
| 只是想降低判重敏感度 | 调 `memkit.json` 的 `dup_threshold` 从 0.85 → 0.92 |

> `dup_threshold` 是 bigram Jaccard 阈值。0.85 意味着"共享 85% 的字符二元组"。中文短文本很容易超 0.85，所以**判断主要靠 `description`**——如果两条 description 用词高度重叠，会被判重。

---

## 4. AI 完全不调记忆工具

这是接入后最常见的问题，且**绝大多数不是 memkit 的问题**。

### 4.1 分层排查（按序，别跳）

| 层 | 检查 | 判据 |
|---|---|---|
| ① server 加载 | 宿主的 MCP 列表里能看到 memkit | 看不到 → §4.2 |
| ② 工具可见 | `tools/list` 返回 6 个 | 用 `python connect.py verify` 验 |
| ③ 被信任/启用 | 宿主侧已授权 | WorkBuddy：连接器页点「信任」 |
| ④ 模型愿意调 | 问一个只有记忆库知道的问题，看是否先 `memory_search` | 不调 → §4.3 |

### 4.2 server 没加载

```bash
# 1) 先证明本体能跑
python ~/.memkit/memkit.py selftest          # 必须 PASSED
python ~/.memkit/memkit.py --root ~/.memkit stats

# 2) 再证明 MCP 能握手
python connect.py verify                     # 期望 VERIFY PASSED
```

`verify` FAILED 的定位：

| 报错 | 根因 | 修复 |
|---|---|---|
| `command not found` / 启动即退 | 配置里的 python 路径不存在 | `connect.py show <host>` 看实际路径；用绝对路径 `MEMKIT_PYTHON=/abs/python` 重新生成 |
| 握手超时 | python 启动太慢（如 conda 环境加载慢） | 换轻量解释器；或用 `-S` 跳过 site 导入 |
| `protocolVersion` 不匹配 | 客户端版本超出协商范围 | 看 `compat.md §1.2`；目前覆盖 3 个版本 |

### 4.3 server 加载了但模型不调

四个真实原因，按发生频率排序：

| 原因 | 表现 | 修复 |
|---|---|---|
| **缺行为约束提示** | 模型正常答，只是从不碰工具 | 把 `~/.memkit/workbuddy-snippet.md` 贴进 Skill / AGENTS.md / system prompt |
| **问题看起来不需要记忆** | 模型觉得"这我知道" | 提问里带明确线索："按我们之前的约定…"、"上次那个 IP 是多少" |
| **工具描述不够强** | 模型扫过 tool list 但没选它 | 已在 `memory_search` 的 description 写明用途与"不足时说明不确定"，不要自己改弱 |
| **宿主没把 MCP 工具暴露给模型** | 工具在列表里但模型看不到 | 查宿主文档的 MCP 工具暴露开关 |

> 第 1 条是 90% 的原因。记忆系统的价值在于模型**猜不到**的本地事实，而模型默认策略是"先猜"。不明确要求它先搜，它就不会搜。

### 4.4 验证提示是否生效

```
# 提示生效时的期望行为
你：我们上次定的告警抑制顺序是什么？
AI：[先调用 memory_search] → 基于结果回答，或明说"记忆里没有"

# 提示无效时的行为
你：我们上次定的告警抑制顺序是什么？
AI：通常是先抑制再聚合…（凭训练数据编）
```

---

## 5. AI 调了但记不住 / 不写

### 5.1 检索到了却不采用

`memory_adopt` 未被调用 = 权重不涨 = 下次排序更靠后 = 越来越查不到。

| 根因 | 判据 | 修复 |
|---|---|---|
| 提示里没说清"采用才强化" | 看你的 snippet 有没有第 2 条 | 补上，原文见 `usage.md §7` |
| 模型不知道 `memory_adopt` 存在 | `tools/list` 里有但它不选 | 提示里点名工具名 |
| 判断标准含糊 | 模型分不清"检索到"和"用了" | 提示里给判据：**这条内容是否出现在最终答案里** |

### 5.2 什么都不写

```bash
$ python ~/.memkit/memkit.py stats
{"memories": 0, ...}
```

装了但库是空的。

| 根因 | 修复 |
|---|---|
| 提示里没有"遇到新决策就写" | 补 snippet 第 3 条 |
| 模型认为不重要 | 提示里给具体触发条件：新决策、根因、被否方案、环境事实变更 |
| `mode: local` 被误解为"不能写" | `local` 档**显式写入完全正常**，只是不接受自动抽取。看 `README.md §3` |

### 5.3 写了但查不回来

几乎总是 `description` 写得太抽象。

```bash
# 差
--description "swap 问题"
# 好
--description "3台Ubuntu服务器 swappiness=1 + 每日18:00回收swap，根因内核默认60"
```

判据：**把未来可能的检索词都塞进 `description`**，包括同义词、数值、专有名词。

---

## 6. `MEMORY.md` 手改后消失

### 现象

手工编辑 `~/.memkit/MEMORY.md`，下次跑任何命令后改动没了。

### 根因

**设计如此**。`MEMORY.md` 是索引，由 `memories/` 目录生成。任何写操作或 `index` 都会重写它。

### 修复

| 想改什么 | 改哪 |
|---|---|
| 某条记忆的摘要文字 | 改 `memories/<type>/<name>.md` 的 `description` 字段 |
| 增加/删除条目 | 增删 `memories/` 下的文件，然后 `index` |
| 索引排序 | 不支持手调；排序由 `pinned` / `importance` / `status` 决定 |

改完源文件后：

```bash
python ~/.memkit/memkit.py index
```

---

## 7. `doctor` 报 problems

### 现象

```json
{
  "memories": 12,
  "index_rows": 9,
  "problems": ["索引行数 9 != 记忆数 12", "悬空链接: [[deleted-one]]"],
  "ok": false
}
```

### 三类问题与处理

| problems 内容 | 含义 | 修复 |
|---|---|---|
| `索引行数 X != 记忆数 Y` | 索引与文件不同步（手改了文件没重建索引，或索引被外部动过） | `python ~/.memkit/memkit.py index` |
| `悬空链接: [[name]]` | 某条记忆的 `## 关联` 指向不存在的记忆 | 删掉那个 `[[name]]`，或补建该条 |
| `悬空引用` | `refs` 字段指向不存在条目 | 同上 |

修复后重跑 `doctor`，`problems` 应为空。

### 索引重建不了

```bash
rm -rf ~/.memkit/.index
python ~/.memkit/memkit.py index
```

`.index/` 是纯派生缓存，删除无风险（**不删** `memories/`）。

---

## 8. `connect.py` 写入后工具没出现

### 8.1 确认到底写没写

```bash
$ python connect.py install workbuddy
== DRY RUN（不会写任何文件；加 --apply 才真正写入）==
[OK ] workbuddy -> ...
```

看到 `DRY RUN` 就是**没写**。这是刻意的安全默认。

```bash
python connect.py install workbuddy --apply
```

### 8.2 各宿主的"写了但不生效"原因

| 宿主 | 原因 | 修复 |
|---|---|---|
| **WorkBuddy** | 未点「信任」 | 连接器管理页 → 找到 memkit → 点「信任」 |
| **Claude Desktop** | 进程未完全退出 | 托盘退出或任务管理器结束进程，再启动。**关窗口不算** |
| **VS Code** | 顶层键写成 `mcpServers` | 必须是 `servers` |
| **OpenCode** | `command` 写成字符串 | 必须是数组，且带 `type: "local"` |
| **Windsurf** | 配置文件放错位置 | 只认 `~/.codeium/windsurf/mcp_config.json` |
| **Continue** | 老版本键名不同 | 改用 `experimental.modelContextProtocolServers` |
| 全部 | 配置里的 python 路径不存在 | `connect.py show <host>` 看路径，用绝对路径重生 |

### 8.3 配置写坏了怎么回滚

`connect.py --apply` 每次写入前自动备份为 `<原文件>.bak.YYYYMMDDHHMMSS`：

```bash
ls ~/.workbuddy/mcp.json.bak.*     # 找最近的备份
cp ~/.workbuddy/mcp.json.bak.20261130132500 ~/.workbuddy/mcp.json
```

JSON 类宿主的另一个兜底：直接删掉 `memkit` 这一项即可，其他 server 配置不受影响。

---

## 9. 中文被替换成 `<redacted>` 且吞了后半句

> **0.2.0 已修**。此条留作历史记录与回归判据。

### 现象（0.1.0）

```bash
$ python memkit.py add --name s3 --description "测试" --body "连接串 password=Abc12345xyz，后续的说明文字也被吞了"
$ python memkit.py read s3
连接串 password=<redacted>
```

**后半句整段消失**——这不是脱敏过度，是**静默丢数据**。

### 根因

```python
# 0.1.0 的错误写法
(re.compile(r"(?i)\b(password|passwd|pwd)\s*[=:]\s*\S+"), r"\1=<redacted>")
```

`\S+` 匹配"所有非空白字符"。中文逗号 `，`、汉字都不是 ASCII 空白，所以 `\S+` 会一路吃掉 `Abc12345xyz，后续的说明文字也被吞了` 整段。

### 修复（0.2.0）

```python
_VALUE = r"""[^\s\u3000-\u303f\u4e00-\u9fff\uff00-\uffef,;'"()\[\]<>]+"""
(re.compile(r"(?i)\b(password|passwd|pwd)\s*[=:]\s*" + _VALUE), r"\1=<redacted>")
```

值边界显式排除：空白 · CJK 标点(U+3000-303F) · 汉字(U+4E00-9FFF) · 全角符号(U+FF00-FFEF) · 常见句读符号。

修复后：

```
连接串 password=<redacted>，后续的说明文字必须保留
```

### 回归保护

`selftest` 第 2b / 2c 项：

- **2b**：断言中文后续正文保留且密钥被替换
- **2c**：**故障注入** —— 临时把边界退回 `\S+`，断言 2b 必须 FAIL

2c 是防自证循环的关键：如果只写 2b，某次重构把边界改回去、恰好测试用的文本没有中文后缀，2b 会假通过。2c 证明"这个断言真的会失败"。

---

## 10. 分数整齐得可疑（bm25 钳平）

> **0.2.0 已修**。此条是最有价值的踩坑记录，留作判据。

### 现象

不同查询词返回的分数**只差元数据权重**，与查询内容无关：

```
1.200   rule/verified     某规则
0.920   decision/candidate 某决策
```

`1.200 = 1.0 × 1.2(status) × 1.0(imp)`，`0.920 = 1.0 × 1.0 × 0.92(imp)` —— 相关性分量恒为 1.0。

### 根因

```python
# 0.1.0 的错误写法
rel = 1.0 / (1.0 + max(0.0, float(rank)))
```

SQLite FTS5 的 `bm25()` 返回**负值**（越负越相关），实测约 `-1.5714285714285714e-06`。

`max(0.0, 负数)` = **0** → `rel = 1.0 / (1.0 + 0) = 1.0`，**恒定**。

结果：排序完全由 `importance × status × pinned × adopted × decay` 决定，**文本相关性贡献为零**。

### 为什么难发现

- 零报错、零异常
- 返回条数、格式全对
- 单条记忆时结果"看起来正常"（就它自己）
- 两条记忆时**也能"正确"排序**（如果元数据权重恰好符合预期）

### 修复（0.2.0）

```python
raw_bm = {r[0]: max(0.0, -float(r[-1])) for r in rows}   # 取负还原正值
max_bm = max(raw_bm.values()) if raw_bm else 0.0
rel_bm = (raw_bm[name] / max_bm) if max_bm > 0 else 0.0  # 按结果集最大值归一
# 叠加 IDF 加权覆盖度，抬升独有术语
cov = sum(idf.get(t, 0.0) for t in toks if t in body_tokens) / denom
rel = 0.55 * rel_bm + 0.45 * cov
```

**为什么要归一化**：bm25 的绝对值随语料规模漂移（实测 ~1e-6 量级），不归一无法与元数据权重相乘。

### 回归保护

`selftest` 第 13 / 13b 项，且**语料必须够大**：

```python
# 关键：必须有足够多的背景文档，否则 IDF 也无法区分
# 5 条含通用词的背景文档 + 1 条含独有术语 zgqrareterm 的文档
```

早期版本只用 2 条文档做这个测试，IDF 无信号，测试**因错误的原因通过**。这是第二个自证循环：

| 版本 | 语料 | 结果 | 为什么 |
|---|---|---|---|
| v1 | 2 条 | 假通过 | IDF 无区分度，任何算法都"通过" |
| v2 | 6 条（含背景词） | 真实通过 | 通用词 IDF 低、独有词 IDF 高 |
| v2 + 13b | 同上 + 故障注入 | 证明会 FAIL | 钳平 `rel` 后断言必须失败 |

---

## 11. 性能与体积

| 指标 | 实测值 | 说明 |
|---|---|---|
| 空库 `db_bytes` | 32,768 B | SQLite 页大小下限 |
| 启动开销 | ~50ms | Python 解释器启动为主 |
| 检索延迟 | <10ms（百条量级） | FTS5 + 内存打分 |
| 单条记忆体积 | ~400-800 B | frontmatter + body |

记忆过万后若变慢：

```bash
python ~/.memkit/memkit.py index     # 重建索引（会 VACUUM 整理）
```

检索为纯本地 SQLite 计算，无网络等待，不设超时参数（旧版曾有 `recall_timeout_ms` 配置项但从未生效，0.4.0 起移除）。

---

## 12. 报错信息索引

| 输出 | 位置 | 含义 | 处理 |
|---|---|---|---|
| `not found: <name>` | `read` / `adopt` | 该 name 不存在 | `list` 找正确名字 |
| `memkit add: error: the following arguments are required: --description` | `add` | 缺必填参数 | `--description` 是唯一必填 |
| （空输出） | `search` | 无命中 | §2 |
| `{"adopted": 0}` | `adopt` | name 不存在（**不报错，静默返回 0**） | 先 `list` 确认名字 |
| `NotADirectoryError` / `FileExistsError` | 任意 | `--root` 指向了文件或路径不可写 | 换目录；别用文件路径当 root |
| `unknown host: X` | `connect.py` | 宿主名不在 13 个之内 | `connect.py list` 查正确名 |
| `现有文件不是合法 JSON，未改动` | `connect.py --apply` | 目标文件语法错 | 先手工修好 JSON |
| `现有 X 不是对象，未改动` | `connect.py --apply` | 顶层键不是 dict | 手工修结构 |
| `SELFTEST FAILED: [...]` | `selftest` | 有断言不过，方括号内是失败标签 | 按标签定位；先 `doctor` |
| `WARN: Claude Code MCP 注册失败` | `install.sh` | `claude mcp add` 非零退出 | 手动跑那条命令看真实报错 |

---

## 14. `doctor` 报 `static stale`

### 现象

```json
{
  "problems": ["static stale: INJECT.md 落后于 memories（宿主会读到旧记忆）→ 运行 brief --static"],
  "ok": false
}
```

### 含义

`INJECT.md`（文件通道的只读注入块）比 `memories/` 下的记忆文件旧。宿主读这个文件，所以它拿到的是**过期记忆**——而且没有任何报错。

### 什么时候会出现

| 触发 | 说明 |
|---|---|
| 直接手改 `memories/*.md` | 绕过 `save()`，不会触发自动刷新 |
| 删除记忆文件后没重建 | 同上 |
| 外部工具同步进来的记忆（git / rsync） | 同理，文件变了但注入块没变 |
| 从 0.3.0 及更早升级 | 旧版没有自动刷新机制 |

正常通过 `add` / `ingest` / MCP `memory_write` 写入时，`save()` 会自动刷新，不会报这个。

### 修复

```bash
python ~/.memkit/memkit.py brief --static --out ~/.memkit/INJECT.md
python ~/.memkit/memkit.py doctor      # 确认 problems 为空
```

如果同时用了 `connect.py file` 并入项目文档，还要刷新那一份：

```bash
python connect.py file ./AGENTS.md --apply
```

### 为什么不做成自动

`doctor` 只检测不自动改。理由：`INJECT.md` 可能在版本控制里，自动重写会造成无意义 diff；由你决定何时刷新。

---

## 15. 并入 `AGENTS.md` 后手工内容不见了

> **不应该发生**。若真的发生，说明你在用整文件覆盖的写法，或踩了旧版本。

### 判据

```bash
grep -c "memkit:static:BEGIN" AGENTS.md   # 必须是 1
grep -c "memkit:static:END" AGENTS.md     # 必须是 1
```

若为 0 → 说明是手工复制粘贴，或用了 `brief --static --out AGENTS.md` **直接覆盖**了整个文件。

### 根因区分

| 做法 | 后果 |
|---|---|
| `python connect.py file ./AGENTS.md --apply` | ✅ 标记块并入，原文保留 |
| `python memkit.py brief --static --out AGENTS.md` | ❌ **整文件覆盖**，原文丢失 |
| 手工复制粘贴 | 🟡 能保留原文，但无法幂等刷新 |

**关键区别**：`--out` 是"写这个文件"，`connect.py file` 是"往这个文件里并入一段"。前者用于独立的 `INJECT.md`，后者用于有人工内容的 `AGENTS.md`。

### 恢复

```bash
ls AGENTS.md.bak.*                       # connect.py 每次写入前自动备份
cp AGENTS.md.bak.20261130140135 AGENTS.md
```

### 防止再犯

改用 `connect.py file`，它有专门回归断言守着（`selftest` 12g 断言人工内容保留、12h 真改 `connect.py` 源码成整覆盖来证明 12g 会失败）。

---

## 16. 什么时候该怀疑不是 memkit 的问题

三个信号：

1. `selftest` 全绿 + `doctor` 干净 + `verify` PASSED → 内核与协议都没问题，问题在宿主侧或提示侧
2. 命令行 `search` 有结果，但 AI 说"记忆里没有" → AI 没调工具，或调了不同 root
3. 只有某个宿主不行，其他都行 → 该宿主的配置键名/路径问题，看 `compat.md §2`

排查到这一层还定不了位，收集三样东西再问：

```bash
python ~/.memkit/memkit.py selftest
python ~/.memkit/memkit.py --root ~/.memkit doctor
python connect.py show <你的宿主>
```

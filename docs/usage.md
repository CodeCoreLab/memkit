# memkit 操作使用手册

> 面向使用者。设计原理见 `README.md`，兼容清单见 `compat.md`，报错处理见 `troubleshooting.md`。
> 本手册所有命令与输出均为实测，非推测。

---

## 0. 三分钟上手

```bash
# 1) 解包安装（幂等，不覆盖已有记忆）
tar xzf memkit-0.2.0.tar.gz && cd memkit-0.2.0
MEMKIT_ROOT=~/.memkit bash install.sh

# 2) 写第一条
python ~/.memkit/memkit.py add \
  --name swap-reclaim-3hosts \
  --description "3台Ubuntu服务器 swappiness=1 + 每日18:00回收swap" \
  --body "10.71.13.7/9/15 内核默认 swappiness=60 导致频繁换页，改 1 并每日 18:00 回收。" \
  --type pitfall --importance 5 --tags "mongo,swap"

# 3) 查回来
python ~/.memkit/memkit.py search "swap 回收"

# 4) 出注入块
python ~/.memkit/memkit.py brief "swap 回收"
```

三条命令跑通 = 内核可用。接 AI 工具见第 6 节。

---

## 1. 安装

### 1.1 前置条件

| 项 | 要求 | 自检命令 |
|---|---|---|
| Python | ≥ 3.10 | `python -V` |
| SQLite FTS5 | 编译进 `sqlite3` 模块 | `python -c "import sqlite3;sqlite3.connect(':memory:').execute('create virtual table t using fts5(a)')"` |
| 第三方向 | **无** | — |

FTS5 自检无输出即通过；报 `OperationalError: no such module: fts5` 见 `troubleshooting.md §1`。

### 1.2 安装脚本做什么

`install.sh` 六步，全程幂等：

| 步 | 动作 | 重复执行时 |
|---|---|---|
| 1 | 校验 python 与 FTS5 | 每次都查 |
| 2 | 建目录 `memories/ .index/ .audit/ .trash/` | `mkdir -p`，不删数据 |
| 3 | 拷 `memkit.py` | **覆盖**（升级脚本本体） |
| 4 | 拷 `memkit.json` | **仅缺失时写**（保护你调过的参数） |
| 5 | 跑 `selftest` | 每次都跑，失败即中止 |
| 6 | `index` 重建索引 + 写 `MEMORY.md` | 每次重建（派生缓存） |

第 7 步可选：检测到 `claude` CLI 就自动注册 MCP（user 作用域）；生成 `workbuddy-snippet.md`。

### 1.3 安装参数

```bash
MEMKIT_ROOT=~/.memkit   bash install.sh   # 记忆库根目录（默认 ~/.memkit）
PYTHON=/usr/bin/python3.11 bash install.sh # 指定解释器
REGISTER_CC=0           bash install.sh   # 跳过 Claude Code 自动注册
```

Windows Git Bash 示例：

```bash
MEMKIT_ROOT="C:/Users/Administrator/.memkit" bash install.sh
```

> 路径用正斜杠。反斜杠在 JSON 里要转义成 `\\`，容易踩坑。

### 1.4 验证安装

```bash
python ~/.memkit/memkit.py --root ~/.memkit selftest   # 期望 SELFTEST PASSED (24/24)
python ~/.memkit/memkit.py --root ~/.memkit doctor     # 期望 "ok": true, "problems": []
```

### 1.5 卸载

```bash
rm -rf ~/.memkit                            # 记忆全删（不可逆，先确认）
claude mcp remove memkit -s user            # 撤销 Claude Code 注册
```

---

## 2. 配置

配置文件 `<ROOT>/memkit.json`，缺失时用内置默认值。

| 键 | 默认 | 含义 | 调整建议 |
|---|---|---|---|
| `mode` | `local` | `local` 零 LLM；`llm` 允许宿主 agent 调 `ingest` 提议候选 | 先跑 `local`，确认纪律后再开 `llm` |
| `core_budget_bytes` | `2048` | 常驻层（pinned + rule + profile）字节预算，进 system prompt | 想更省 → 1024；规则多 → 3072 |
| `recall_budget_bytes` | `4096` | 召回层字节预算，按 query 注入 | 长上下文模型可到 8192 |
| `recall_top_k` | `5` | 召回条数上限 | 3 更聚焦，8 更全但易稀释 |
| `mmr_lambda` | `0.75` | `1.0` 纯相关度；越小冗余惩罚越重 | 同一件事多份复述 → 降到 0.6 |
| `dup_threshold` | `0.85` | bigram Jaccard 判重阈值，达到即合并 | 误合并多 → 0.9；重复多 → 0.8 |
| `export_min_adopt` | `3` | 采用多少次够格导出为规则草案 | 严格 → 5 |
| `redact` | `true` | 写入单点脱敏 | **不要关** |

优先级：命令行 `--root` / 环境变量 `MEMKIT_ROOT` > `<ROOT>/memkit.json` > 内置默认。

> `mode` 只影响行为提示与 `ingest` 的宽松度，**打分公式两档完全相同**（永远无模型）。这是刻意的：打分涉及每次检索，掺模型等于每次检索都花钱且不可复现。

---

## 3. 记忆怎么写

### 3.1 七个 type 怎么选

| type | 判据（一句话） | 例子 | 半衰期 |
|---|---|---|---|
| `fact` | 客观环境事实，换个时间可能变 | "InfluxDB 在 10.71.7.99:8186，库 quote-v3" | 90 天 |
| `decision` | 选了 A 没选 B，**含理由** | "弃用 Zabbix API 改 SSH 采集，因 API 只暴露聚合值" | 730 天 |
| `pitfall` | 现象 → 根因 → 修复 | "bm25 返回负值被钳平导致排序退化成元数据权重" | 365 天 |
| `scene` | 一次事件的多条事实合并成一条 | "Grafana 仪表盘丢失：手动进程打开了错误 DB" | 120 天 |
| `profile` | 长期偏好、输出规范 | "默认简洁，只报结果与待决策点" | 3650 天 |
| `rule` | 升格为纪律的约束 | "删除前必须 cp -a 备份到可寻址位置" | 3650 天 |
| `topic` | 未完成事项 + 目标句 | "推进 Jira API 迁移 HLWYWYWZ-38" | 30 天 |

选错 type 的代价只是衰减速度不对，不会丢数据。**宁愿先写 `fact`，采用几次后改**。

### 3.2 scope 怎么填

| scope | 用途 |
|---|---|
| `general` | 跨项目通用（默认） |
| `tool-self` | 工具自身开发史，`export-rules` 默认排除 |
| `项目名`（如 `ops-platform`） | 域隔离，检索时用 `--scope` 收窄 |

type 回答"这是什么抽象层"，scope 回答"属于哪个域"。两者正交。

### 3.3 description 是最重要的字段

`description` 是**唯一进索引的一行**，也是 AI 检索时看到的第一眼内容。

```bash
# 差：查不到
--description "swap 问题"

# 好：术语 + 现象 + 结论都在
--description "3台Ubuntu服务器 swappiness=1 + 每日18:00回收swap，根因内核默认60"
```

判据：**你未来会用哪些词查它，就把哪些词写进去**，包括同义词和具体数值。

### 3.4 CLI 写入

```bash
python ~/.memkit/memkit.py add \
  --name <唯一名，kebab-case> \
  --description "<一行摘要>" \
  --body "<正文，可多行>" \
  --type <fact|decision|pitfall|scene|profile|rule|topic> \
  --scope <general|tool-self|项目名> \
  --importance <1-5> \
  --tags "a,b,c" \
  [--pinned]      # 进常驻层，永不被预算挤掉
  [--verified]    # 直接标 verified（默认 candidate）
```

实测回执：

```
{"added": ["swap-reclaim-3hosts"], "duplicates": [], "superseded": [], "rejected": []}
```

`duplicates` 非空 = 判定与已有记忆重复（已合并或跳过）；`superseded` 非空 = 判定为冲突升级（旧条标 `superseded`，新条带 `-v2` 后缀并互链）。

### 3.5 批量导入（`ingest`）

`local` 档等价于批量手写；`llm` 档是宿主 agent 提议候选的入口。

```bash
# 从文件
python ~/.memkit/memkit.py ingest --file candidates.json

# 从 stdin
echo '[{"description":"...","body":"...","type":"pitfall"}]' | python ~/.memkit/memkit.py ingest
```

JSON 数组，每项字段：

```json
{
  "name": "可选，缺省由 description 生成",
  "description": "一行摘要",
  "body": "正文",
  "type": "pitfall",
  "scope": "general",
  "importance": 4,
  "tags": ["mongo"],
  "pinned": false,
  "status": "candidate"
}
```

字段处理规则：

| 情况 | 行为 |
|---|---|
| `body` 与 `description` 都空 | `rejected: empty` |
| `type` 不在七类内 | `rejected: bad type X` |
| 与已有记忆相似度 ≥ `dup_threshold` 且同名 | **合并**（覆盖 body，importance 取大） |
| 与已有记忆同名但相似度低 | **冲突升级**：旧条 `superseded`，新条 `-v2` 并互链 |
| 与不同名记忆高度相似 | `duplicates` 记录并跳过 |
| 单条抛异常 | 只 `rejected` 该条，不影响整批 |

`--auto-verify` 让本批直接以 `verified` 落库，跳过 candidate 阶段。**批量导入历史资料时慎用**——未经采用验证的 verified 会污染权重。

### 3.6 直接写 Markdown（不推荐但可行）

`memories/<type>/<name>.md` 就是事实源，手写也生效。改完必须：

```bash
python ~/.memkit/memkit.py index    # 重建索引 + 重写 MEMORY.md
```

> 别直接手改 `MEMORY.md`——它是生成的，下次 `index` 会被覆盖。要改索引内容就改源文件。

---

## 4. 记忆怎么查

### 4.1 `search` — 检索

```bash
python ~/.memkit/memkit.py search "swap 回收 为什么" -k 3 --type pitfall --scope general
```

实测输出（`分数\ttype/status\tname\tdescription`）：

```
1.000	pitfall/candidate	swap-reclaim-3hosts	3台Ubuntu服务器swappiness=1+每日18:00回收swap
```

分数是**相对值**，只用于同批结果排序，不跨查询比较。第一项恒为 1.000（归一化基准）。

参数：

| 参数 | 作用 |
|---|---|
| `-k N` | 返回条数，默认用配置 `recall_top_k` |
| `--type X` | 按类型过滤 |
| `--scope Y` | 按域过滤 |
| `--json` | 机器可读 |

`superseded` 状态的记忆默认不返回（除非显式 `--status`）。

### 4.2 `read` — 读原文

```bash
python ~/.memkit/memkit.py read swap-reclaim-3hosts
```

### 4.3 `list` — 枚举

```bash
python ~/.memkit/memkit.py list
python ~/.memkit/memkit.py list --type rule --status verified
```

### 4.4 `brief` — 生成注入块

```bash
python ~/.memkit/memkit.py brief "swap 回收"   # 核心层 + 召回层
python ~/.memkit/memkit.py brief              # 只有核心层
```

实测输出：

```markdown
<!-- memkit:core -->
## 常驻记忆（核心层）
- [rule] r1: 禁止裸删生产文件

<!-- memkit:recall -->
## 相关记忆（召回层 · 按需，不一定充分）
- [pitfall/candidate] **t1** — 3台Ubuntu服务器swappiness=1+每日18:00回收swap
  10.71.13.7/9/15 三台 Ubuntu 24.04，内核默认 swappiness=60 导致频繁换页，改 1 并每日 18:00 回收。

> 用法纪律：以上仅为候选证据。若不足以回答，明确说「记忆不足」并继续检索；只有被最终答案实际采用时才调用 memory_adopt 强化。
```

关键性质：

- **双预算硬截断**，按 UTF-8 字节原子切（不会切出半个汉字）
- 核心层装 `pinned` + `rule` + `profile`，**不装**临时话题
- 召回层附带"不一定充分"的免责，防止 AI 拿半条证据编答案
- 尾部固定附用法纪律，这是 prompt 的一部分，不是装饰

### 4.5 `adopt` — 标记采用（唯一强化通道）

```bash
python ~/.memkit/memkit.py adopt swap-reclaim-3hosts
```

回执 `{"adopted": 1}` 是**本次增量**，不是累计值。连调两次都是 `1`，但文件里的 `adopted` 字段会从 0 涨到 2：

```bash
$ python ~/.memkit/memkit.py adopt bm25-trap
{"adopted": 1}
$ python ~/.memkit/memkit.py adopt bm25-trap
{"adopted": 1}          # 仍是 1 —— 这是本次增量
$ python ~/.memkit/memkit.py read bm25-trap | grep adopted
adopted: 2              # 累计值看文件
```

`{"adopted": 0}` 表示该 name 不存在（**静默返回 0，不报错**）——先 `list` 确认名字。

这是 memkit 与多数记忆插件的核心差异：

| | 常规做法 | memkit |
|---|---|---|
| 检索命中 | `adopted + 1`，权重上升 | **不动** |
| 答案真用了 | 无区分 | `adopted + 1`，权重上升 |
| 后果 | 被反复检索的错记忆自我强化，越用越歪 | 只有真正有用的记忆浮上来 |

`adopted` 达到 2 自动 `candidate → verified`；达到 `export_min_adopt` 可导出为规则草案。

> 判断标准就一条：**这条记忆的内容是否出现在你最终答案里**。检索到了但没用上，不算。

### 4.6 `delete` — 删除（软删除）

```bash
python ~/.memkit/memkit.py delete <name> [name2 ...]
```

- 文件移入 `.trash/`（带时间戳前缀，不真正删）；检索、`MEMORY.md`、`INJECT.md` 三处同步消失，**无需手动刷新**
- 回执 `{"deleted": 1}`；name 不存在或名字非法（含 `/`、`..`）返回 `0`，幂等
- 恢复：把 `.trash/<ts>-<type>-<name>.md` 移回 `memories/<type>/` 后运行 `python memkit.py index`

### 4.7 `export-rules` — 导升格规则

```bash
python ~/.memkit/memkit.py export-rules --min-adopt 3
```

实测输出：

```json
[
  {
    "name": "t1",
    "type": "pitfall",
    "scope": "general",
    "adopted": 0,
    "importance": 5,
    "rule_draft": "3台Ubuntu服务器swappiness=1+每日18:00回收swap —— 10.71.13.7/9/15 ...",
    "source": "memories/pitfall/t1.md"
  }
]
```

默认排除 `scope: tool-self`。产出是**草案**，人工过一遍再写进 `rules/`。

### 4.7 `stats` / `doctor`

```bash
python ~/.memkit/memkit.py stats    # 计数与体积
python ~/.memkit/memkit.py doctor   # 一致性体检
```

`doctor` 的 `problems` 数组为空即健康。它能查出：索引行数与文件数不符、`[[name]]` 指向不存在的记忆、悬空引用。

### 4.8 `index` — 重建索引

```bash
python ~/.memkit/memkit.py index
```

`index` 也是"索引是派生缓存"这条纪律的兑现方式：删掉 `.index/` 目录后，下一次任何操作都会自动重建。

---

## 5. 日常维护

| 频率 | 动作 | 命令 |
|---|---|---|
| 每周 | 体检 | `doctor` |
| 每周 | 看重复堆积 | `list \| sort` 后肉眼扫，或用 `search` 撞词 |
| 每月 | 导出规则草案 | `export-rules`，人工审后并入 `rules/` |
| 每月 | 收紧 | 把长期不采用的 `candidate` 改 `superseded` 或删除 |
| 升级时 | 备份 | `tar czf memkit-backup-$(date +%F).tgz ~/.memkit` |

清理过期记忆：

```bash
glob="python ~/.memkit/memkit.py"   # 占位示意
# 例：删除某条（不可逆，先 read 确认）
rm ~/.memkit/memories/topic/old-topic.md && python ~/.memkit/memkit.py index
```

> 记忆库是纯文件，**你的常规备份工具能直接覆盖它**。`.index/` 可排除。

---

## 6. 接入 AI 工具

### 6.1 通用做法

任何支持 MCP 的工具都是同一套：告诉它"用 `python <ROOT>/memkit.py --root <ROOT> mcp` 启动"。

`connect.py` 帮你生成配置：

```bash
python connect.py list                    # 看支持的 13 个宿主 + 本机检测结果
python connect.py show workbuddy          # 看该宿主将写入的片段（不落盘）
python connect.py install workbuddy       # 演练（默认 dry-run，不写文件）
python connect.py install workbuddy --apply  # 真正写入（自动备份原文件）
python connect.py verify                  # 真跑 MCP 握手验证
```

> **`install` 默认 dry-run**。不加 `--apply` 绝不碰任何文件。这是硬设计：配置写错位置的成本远高于多敲 8 个字符。

### 6.2 WorkBuddy

```bash
python connect.py install workbuddy --apply
```

写入 `~/.workbuddy/mcp.json` 的 `mcpServers.memkit`。**之后必须到连接器管理页对 memkit 点「信任」**，否则不生效。

再生成行为约束（可选但强烈建议）：

```bash
cat ~/.memkit/workbuddy-snippet.md    # install.sh 已生成
```

把它贴进 Skill 或项目 AGENTS.md，AI 才会主动 `memory_search` 而不是等你提醒。

### 6.3 Claude Code

```bash
claude mcp add memkit -s user -- python ~/.memkit/memkit.py --root ~/.memkit mcp
claude mcp list     # 确认出现 memkit
```

`-s user` = 全局作用域；`-s project` = 只当前项目（写 `.mcp.json`，会进版本控制，注意路径）。

### 6.4 DSH

DSH 走 MCP 桥。也可同时用其 Cordis 原生记忆插件——两者不冲突，但**别让两边都写同一批事实**，否则记忆碎成两份（这正是 memkit 要解决的问题）。

### 6.5 不支持 MCP 的宿主：文件通道

生成只读注入块，并入宿主的 `AGENTS.md` / `CLAUDE.md` / Skill 即完成零协议接入。

```bash
# install.sh 已自动生成一份（无 query，只含常驻层）
python ~/.memkit/memkit.py brief --static --out ~/.memkit/INJECT.md

# 带查询词，只渲染相关部分
python ~/.memkit/memkit.py brief "告警抑制顺序" --static --out ~/proj/memkit-inject.md
```

参数：

| 参数 | 作用 |
|---|---|
| `--static` | 附「本通道的读写边界」表与使用纪律，声明只能读 |
| `--out <路径>` | 写入文件；`-` 表示 stdout |
| 位置参数 `query` | 额外渲染召回层（不加则只有常驻层）。注意是位置参数，**不是** `--query` |

**为什么必须用 `--out` 而不是 shell 重定向**

```bash
# ❌ 不要这样：Windows 默认代码页会把中文写成乱码
python memkit.py brief --static > INJECT.md

# ✅ 这样：--out 内部强制 UTF-8 + LF
python memkit.py brief --static --out INJECT.md
```

`--out` 走与事实源相同的 `atomic_write`，实测输出无 BOM、无 CRLF、UTF-8 可解码。

**静态块与动态块的区别**

| | `brief`（动态） | `brief --static`（文件） |
|---|---|---|
| 用途 | 塞进 MCP 返回 / 单次注入 | 落成文件供宿主自动加载 |
| 尾部说明 | 用法纪律（采用才强化） | 用法纪律 + **读写边界表** |
| 能力声明 | 隐含可写（有 MCP） | 显式写死"不可手改本文件" |

**为什么静态块必须声明只读**：静态文件改了下一次 `--static` 生成就被覆盖。不写清会误导模型以为改它能生效，白干一轮。这条由 `selftest` 12b/12c/12d 守着（含故障注入）。

**并入项目文档（推荐做法）**

别手工复制粘贴，用 `connect.py file`，它会用定界标记并入，且**保留文件里已有的内容**：

```bash
python connect.py file ./AGENTS.md                    # 演练（默认 dry-run）
python connect.py file ./AGENTS.md "告警抑制" --apply  # 真正写入
```

行为：

| 情况 | 动作 | 结果 |
|---|---|---|
| 目标无标记块 | `appended` | 在文件末尾追加标记块，原文一字不动 |
| 已有标记块 | `refreshed` | **只替换标记内那一段**，标记外的人工内容保留 |
| 重复执行 | `refreshed` | 幂等，标记恒为一对，不会重复追加 |

```markdown
# 你的 AGENTS.md（人工内容）

...人工写的东西...

<!-- memkit:static:BEGIN -->
（这段由 memkit 维护，可被刷新覆盖）
<!-- memkit:static:END -->
```

> **为什么用标记块而不是整文件覆盖**：目标是用户的 `AGENTS.md` / `CLAUDE.md`，整覆盖等于删人家文件。这条有专门回归断言（selftest 12g/12h，12h 是真改 `connect.py` 源码为整覆盖来证明断言会失败）。

**静态块会自动刷新**

写记忆时 `save()` 会顺带刷新已存在的 `INJECT.md`，无需手动重跑。若二者仍不同步（比如你直接手改了 `memories/` 下的文件），`doctor` 会报：

```
static stale: INJECT.md 落后于 memories（宿主会读到旧记忆）→ 运行 brief --static
```

**已知边界**：用 `--query` 渲染出的注入块会被常驻层视图覆盖（因为 `INJECT.md` 只保留一份）。需要按查询定制就另存到别的文件名。

### 6.6 其余宿主

`python connect.py list` 查看全部 13 个。细节差异见 `compat.md §2`。

---

## 7. 工作纪律（照抄给你的 AI）

这段是 memkit 能不能用好 80% 的决定因素，比任何参数都重要：

```markdown
## 跨会话记忆（memkit）

1. 回答涉及历史决策/踩坑/环境事实前 → 先 `memory_search`；
   不足则换词再搜一次；仍不足就明说「记忆不足」，不要编。
2. 只有被最终答案**实际采用**的记忆才调 `memory_adopt`；
   检索命中不算（避免记忆污染）。
3. 遇到新决策/根因/被否方案 → `memory_write`，
   `description` 写一行可检索摘要（含关键术语与数值）。
4. 用 MCP 三工具，不要直接改 `MEMORY.md`（会被覆盖）。
```

四条规则对应四个真实失效模式：

| 规则 | 不加会怎样 |
|---|---|
| 先搜再说 | AI 凭训练数据编环境事实（IP、端口、库名全是假的） |
| 采用才强化 | 错记忆被反复检索而自我加固 |
| 主动写 | 记忆库长期空着，等于没装 |
| 不手改索引 | 手改内容下次 `index` 被抹掉，白干 |

---

## 8. 命令速查

```bash
# 环境
python ~/.memkit/memkit.py --root ~/.memkit <cmd>   # 显式指定根
export MEMKIT_ROOT=~/.memkit                        # 或走环境变量
python ~/.memkit/memkit.py selftest                 # 52 项自检
python ~/.memkit/memkit.py doctor                   # 一致性体检
python ~/.memkit/memkit.py stats                    # 计数

# 写
add   --name N --description D [--body B] [--type T] [--scope S] [--importance 1-5] [--tags a,b] [--pinned] [--verified]
ingest --file f.json [--auto-verify]

# 读
search "q" [-k N] [--type T] [--scope S]     # 检索
read   <name>                               # 读原文
list   [--type T] [--scope S] [--status S]  # 枚举
brief  ["q"]                                # 注入块（动态）
brief  --static ["q"] [--out 路径]          # 注入块（文件通道，落盘供宿主自动加载）

# 治理
adopt        <name> [name2 ...]             # 标记采用
delete       <name> [name2 ...]             # 删除（移入 .trash/，派生视图自动刷新）
export-rules [--min-adopt N]                # 导出规则草案
index                                       # 重建索引

# 集成
mcp                                          # MCP stdio server
python connect.py {list|show|install|verify|file}
```

所有子命令都支持 `--json`，位置在子命令前后均可。

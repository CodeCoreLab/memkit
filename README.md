# memkit — 跨 harness 记忆内核（纯本地 / LLM 增强双档）

预测缺口不是"缺一个记忆插件"，而是"记忆在 WorkBuddy / Claude Code / dsh 之间是碎的"。
memkit 用 **一份 Markdown 事实源 + 四条可降级通道** 把这件事收敛：三个工具读同一份目录，零第三方依赖。

---

## 0. 通道模型（为什么不是单一"插件"或"纯 MCP"）

**结论：没有任何单一形态能覆盖全部平台。** 正确做法是分层可降级，MCP 主、文件备、CLI 兜底、插件明确不做。

| 通道 | 承载 | 通用性 | 状态 |
|---|---|---|---|
| **① MCP**（主） | 读 + 写 + 检索 + 采用，全能力 | 有 MCP 的宿主均可 | ✅ 已实现 |
| **② 文件**（备） | 只读注入块 + 事实源直读 | 100%，有文件系统即可 | ✅ 已实现（`brief --static` + `connect.py file`） |
| **③ CLI**（兜底） | 与 MCP 等价的全部能力 | 100%，能执行进程即可 | ✅ 已实现 |
| **④ 插件**（增强） | 自动抽取、深度集成、UI | 仅单宿主 | ❌ **明确不做** |

第 ④ 条不做是刻意的：插件写得越深，越出不了自家生态。12 个 dsh 记忆插件在 WorkBuddy 里全部加载不了，就是这条的实证。

**三条可用通道写的是同一份目录、同一套状态机**。MCP 只是接入方式之一，不是内核——所以任何一条通道挂了，记忆本身不丢。

---

## 1. 它解决什么

| 现状 | memkit |
|---|---|
| dsh 插件产物 WorkBuddy 读不到 | 记忆是纯 Markdown，任何工具可读 |
| Claude Code 与 WorkBuddy 各存一份 | 同一目录，MCP 双端挂载 |
| 自动摘取怕污染、手动写又漏 | 写入过单点守卫（脱敏/判重/冲突），但仍只写你同意的内容 |
| 检索命中就强化 → 记忆越用越歪 | **只有被最终答案采用才强化** |
| 注入无预算 → 塞爆上下文 | 常驻层/召回层双字节预算，硬截断 |
| 想省钱就完全不能用 | `mode: local` 零 LLM 可跑；`llm` 才开增强 |

---

## 2. 快速开始

### 2.1 从分发包安装（推荐）

```bash
# 校验完整性（Linux/macOS）
sha256sum -c SHA256SUMS

# 解包安装（tar.gz 或 zip 任选）
tar xzf memkit-0.2.0.tar.gz && cd memkit-0.2.0 && MEMKIT_ROOT=~/.memkit bash install.sh
# 或
unzip memkit-0.2.0.zip && cd memkit-0.2.0 && MEMKIT_ROOT=~/.memkit bash install.sh
```

### 2.2 直接用源码

```bash
# 安装（幂等，不覆盖已有记忆）
MEMKIT_ROOT=~/.memkit bash install.sh

# 写入
python ~/.memkit/memkit.py add \
  --name swap-reclaim-3hosts \
  --description "3台Ubuntu服务器swappiness=1+每日18:00回收swap" \
  --body "10.71.13.7/9/15 三台 Ubuntu 24.04，内核默认 swappiness=60 导致频繁换页，改 1 并每日 18:00 回收。" \
  --type pitfall --importance 5 --tags "mongo,swap"

# 检索
python ~/.memkit/memkit.py search "swap 回收 为什么"

# 注入块（核心层 + 召回层）
python ~/.memkit/memkit.py brief "告警抑制顺序"

# 自检
python ~/.memkit/memkit.py doctor
```

### 2.3 接入 AI 工具

```bash
python connect.py list                     # 看支持的 13 个宿主 + 本机检测
python connect.py install workbuddy        # 演练（默认 dry-run，不写文件）
python connect.py install workbuddy --apply # 真正写入（自动备份）
python connect.py verify                   # 真跑 MCP 握手
```

### 2.4 不支持 MCP 的宿主：走文件通道

```bash
# 生成只读注入块（install.sh 已自动生成 ~/.memkit/INJECT.md）
python ~/.memkit/memkit.py brief --static --out ~/.memkit/INJECT.md

# 带查询词，只渲染相关部分
python ~/.memkit/memkit.py brief "告警抑制" --static --out ~/proj/memkit-inject.md
```

把内容并入宿主的 `AGENTS.md` / `CLAUDE.md` / Skill，即完成零协议接入。

> **必须用 `--out`，别用 shell 重定向。** Windows 默认代码页会把中文写成乱码，`--out` 内部强制 UTF-8 + LF（已实测无 BOM、无 CRLF）。

细节见 `docs/usage.md §6`、`docs/compat.md §2`。

---

## 3. 两个运行档

| | `local`（默认） | `llm` |
|---|---|---|
| 写入来源 | 仅显式（人/AI 主动调 `memory_write`） | 同左 + 宿主 agent 用 `ingest` 批量提议候选 |
| 打分 | 纯公式（BM25 + IDF 覆盖度 + 衰减 + 元数据） | 同左（**打分仍然无模型**，模型只做抽取/判定） |
| token 成本 | **0** | 抽取/判定时才花 |
| 依赖 | Python 3.10+ 标准库 | 同左（LLM 调用在宿主侧，不在内核里） |
| 适用 | 敏感会话、离线、拒绝额外花费 | 日常主力 |

切换：改 `memkit.json` 的 `mode`，或命令行 `--mode llm`（仅影响 `ingest` 的行为提示，内核逻辑不变）。

**设计取舍**：内核不含任何 LLM 调用代码。理由——LLM 路由/降级/计费在宿主已有一套（`llm_endpoints.yaml`），内核再写一套就是第二个真源。

---

## 4. 目录结构

```
~/.memkit/
├── MEMORY.md                     # 索引：每条一行指针，自动生成（手改会被覆盖）
├── memories/                     # 一记忆一文件（照搬 Claude Code auto memory 格式）
│   ├── fact/
│   ├── decision/
│   ├── pitfall/
│   ├── scene/
│   ├── profile/
│   ├── rule/
│   └── topic/
├── .index/memkit.db              # SQLite FTS5 派生索引（可删可重建）
├── .audit/audit.jsonl            # 写入/检索/采用审计（不记正文）
├── .trash/                       # 预留
└── memkit.json                   # 配置
```

单条记忆格式：

```markdown
---
name: swap-reclaim-3hosts
description: "3台Ubuntu服务器swappiness=1+每日18:00回收swap"
type: pitfall
scope: general
status: candidate
importance: 5
pinned: false
tags: [mongo, swap]
created: 2026-11-30T05:12:43Z
modified: 2026-11-30T05:12:43Z
adopted: 0
last_adopted: null
---

正文……

## 关联
- [[grafana-dup-db-trap]]
```

---

## 5. 记忆分区（类型 × scope）

| type | 放什么 | 半衰期 | 典型来源 |
|---|---|---|---|
| `fact` | 环境事实、参数、路径 | 90 天 | 排查时确认的客观事实 |
| `decision` | 决策与理由、被否方案 | 730 天 | 架构选型、方案评审 |
| `pitfall` | 现象→根因→修复 | 365 天 | 踩坑 |
| `scene` | 同一件事的多条事实合并 | 120 天 | 事件复盘 |
| `profile` | 偏好、输出规范、画像 | 3650 天 | 长期偏好 |
| `rule` | 行为准则（可导出到 `rules/`） | 3650 天 | 升格后的纪律 |
| `topic` | 进行中的话题（带目标句） | 30 天 | 未完成事项 |

**scope** 建议取值：`general`（跨项目通用）/ `tool-self`（工具自身开发史，排除在规则导出外）/ 项目名。

> 两个维度正交：type 回答"这是什么抽象层"，scope 回答"属于哪个域"。这是把 prime-memory 的 L0-L3 与 chronicle 的 general/tool-self 合并的结果。

---

## 6. 检索打分（可解释，无向量）

```
rel   = 0.55 × 归一化BM25 + 0.45 × IDF加权查询词覆盖度
decay = 0.5 ^ (距上次采用或修改的天数 / 该类型半衰期)
score = rel × decay × 重要度权重 × 采用权重 × 置顶权重 × 状态权重
最终  = MMR 去冗余（用 bigram 相似度替代向量）
```

各项依据：

| 分量 | 来源 | 为什么 |
|---|---|---|
| BM25 归一化 | 实测 | FTS5 bm25 返回负值且绝对值随语料漂移（实测 ~1e-6），**不归一化会让排序退化为纯元数据权重**（本项目已踩此坑并留回归测试） |
| IDF 覆盖度 | 借鉴 fish-memory | CJK bigram 让通用词重复命中，运维独有术语必须能被抬起来 |
| 半衰期衰减 | fish-memory（30 天）/ DSH-Mem0（90 天） | 分类型半衰期，决策/规则几乎不衰减 |
| 采用才强化 | **StrataGate** | 检索命中不加分，只有被最终答案采用才 `adopted+1` |
| 状态权重 | ascrm/dsh-memory | `verified > candidate > disputed`，`superseded` 默认不返回 |
| MMR 冗余惩罚 | 标准 MMR，去向量化 | 无 embedding 也能避免 top-k 全是同一件事的复述 |

---

## 7. 工具面（MCP 7 个 / CLI 14 个 / 文件 1 个）

### 7.1 MCP 通道（Claude Code / WorkBuddy 共用）

| 工具 | 作用 |
|---|---|
| `memory_search` | 检索候选（明确告知"不代表证据充分"，检索不强化） |
| `memory_read` | 读原文 |
| `memory_write` | 写入（自动脱敏 + 判重合并，默认 candidate） |
| `memory_adopt` | 标记被最终答案采用（唯一强化通道） |
| `memory_delete` | 删除（移入 `.trash/` 软删除，派生视图自动刷新） |
| `memory_list` | 按 type/scope/status 列举 |
| `memory_brief` | 返回带预算的可注入块 |

### 7.2 文件通道

| 产物 | 内容 | 能力 |
|---|---|---|
| `INJECT.md` | 常驻层 + （可选）召回层 + 读写边界声明 | **只读** |

生成的块自带「本通道的读写边界」表，明确写死：读 ✅ / 写 ❌ 不可手改 / 检索更多 ❌ / 强化 ❌，并给出对应 CLI 命令。理由是静态文件**改了下一次生成就被覆盖**，不写清会误导模型。

### 7.3 注册方式

注册到 Claude Code：

```bash
claude mcp add memkit -s user -- python ~/.memkit/memkit.py --root ~/.memkit mcp
```

注册到 WorkBuddy（`~/.workbuddy/mcp.json`）：

```json
{
  "mcpServers": {
    "memkit": {
      "command": "python",
      "args": ["C:/Users/Administrator/.memkit/memkit.py", "--root", "C:/Users/Administrator/.memkit", "mcp"]
    }
  }
}
```

> WorkBuddy 侧需到连接器管理页对新 server 点「信任」才生效。

---

## 8. 治理规则（照搬别人的教训）

| 规则 | 出处 |
|---|---|
| 索引是派生缓存，删了自动重建 | ascrm/dsh-memory「文件即事实」 |
| 写入路径单点过脱敏守卫 | auto-memory「已脱敏回执」/ DSH-Mem0「捕获前脱敏」 |
| 相似度 ≥0.85 合并而非新建 | 防同一事实多份表述 |
| 冲突则旧条 `superseded` + 新条 `[[旧]]` 互链 | 保留演化痕迹，不静默覆盖 |
| 自动操作只动自己写的、不碰 pinned | DSH-Mem0 巡检边界 |
| 常驻层有独立预算，避免索引尾部先被截断 | dsh-plugin-memory per-file budget |
| 存储按库根共享，不按会话隔离 | fish-memory 作者自认串味后放弃共享的教训 |
| 审计不记正文与查询原文 | ascrm/dsh-memory |

---

## 9. 验证

```bash
python memkit.py selftest      # 52 项内置断言，含七组故障注入对照
python memkit.py doctor        # 索引一致性、悬空链接、坏文件、派生视图新鲜度
```

`selftest` 覆盖：
1. 写入与计数 · 2. 脱敏生效 · 2b/2c. 脱敏不吞中文正文（+ 故障注入）·
3. 中文 bigram 检索 · 4. 判重 · 5. 采用强化自动升 verified ·
6. 检索不强化 · 7. MMR 返回不同条目 · 8. brief 双预算 · 9. MEMORY.md 生成 ·
10. 删库后自动重建 · 11. 悬空链接检出 · 12. 规则导出 ·
12b/12c/12d. 文件通道静态块含边界声明、与动态 brief 同源、故障注入证明断言会 FAIL ·
12e/12f. 静态块随 `save` 自动刷新 + 故障注入 ·
12g/12h. `connect.py file` 保留人工内容、重复执行只刷新 + 真改源码故障注入 ·
13/13b. **排序由文本相关度主导（回归 bm25 钳平缺陷）+ 故障注入证明断言会 FAIL** ·
14. **MCP 子进程全链路**（版本协商 / tools/list / tools/call / 未知工具 isError / resources/list / ping / 退出码） ·
15/15b. **改 type 不留孤儿文件（回归死条件）+ 故障注入** ·
16. 全空白 description 不崩（回归 `splitlines()[0]` 越界） ·
17/17b. **冲突命名不覆盖已有记忆（回归 -v2 撞名丢数据）+ 故障注入** ·
18. **内容命中他人时只报冲突，不张冠李戴合并同名旧条目** ·
19/19b. **外部手改/删文件后读入口自愈（INJECT+MEMORY 零手动刷新）+ 故障注入** ·
20. 删除：入 `.trash/`、检索/INJECT/MEMORY 三处同步、幂等 ·
21. 坏文件不静默消失（doctor 报 unreadable） ·
22. 索引库损坏自动重建

> 第 13 项要求语料 ≥6 条。只有 2 条时 IDF 无区分度，测试会**因错误的原因通过**——这是本项目踩过的第二个自证循环。

---

## 9.5 文档

| 文档 | 内容 |
|---|---|
| `docs/usage.md` | 操作使用手册：安装、配置、七类记忆怎么选、检索、维护、接入、工作纪律 |
| `docs/compat.md` | AI 工具通用兼容：协议层 / 宿主层 / 功能层 / 格式层，逐层标注验证等级 |
| `docs/troubleshooting.md` | 排障手册：13 节 + 报错索引 + 两个历史缺陷的完整复盘 |
| `docs/install-checklist.md` | 接入第三方记忆插件（prime-memory / chronicle）的核对清单 |
| `docs/source-review.md` | StrataGate vs prime-memory 设计对比 |
| `CHANGELOG.md` | 版本变更与已知边界 |

打包分发：

```bash
python build.py --check     # 发布前预检
python build.py            # 产出 dist/memkit-<ver>.zip / .tar.gz / SHA256SUMS
```

---

## 10. 已知边界（明确不做）

- **不做向量检索**：无 embedding，语义近似靠 bigram + IDF。要语义请自行加层，内核不内置。
- **不做自动抽取**：`mode: llm` 也需要宿主 agent 主动调 `ingest`，内核不轮询会话。
- **不做跨机同步**：多机请自行 git / rsync，`.index/` 不入版本控制。
- **不做多用户**：单人本地场景，无 user_id 隔离。
- **不做 Web UI**：只有 CLI 与 MCP。
- **不做中文分词库**：用 bigram 替代 jieba，代价是"停车"会命中"车站"类部分误报，换零原生依赖。

---

## 11. 与其他方案的关系

| 方案 | 关系 |
|---|---|
| dsh-prime-memory | 借鉴其分层蒸馏与注入纪律；memkit 不做蒸馏，抽象层靠 type 而非自动 pipeline |
| dsh-chronicle | 借鉴 general/tool-self 分区与"规则导出"；memkit 的 `export-rules` 是同一思路的最小实现 |
| StrataGate | 借鉴"证据门 + 采用才强化"，这是 memkit 打分模型的核心差异点 |
| ascrm/dsh-memory | 借鉴信任状态机与"索引可重建" |
| dsh-auto-memory | **格式照搬**（一文件一条 + frontmatter + `[[name]]` + MEMORY.md 指针），因此 Claude Code 原生方案与之互通 |
| fish-memory | 借鉴半衰期；但**反其道**用库根共享而非按会话隔离 |

---

_Version 0.4.0 · 零第三方依赖 · Python 3.10+ · 需 SQLite FTS5 · MIT_

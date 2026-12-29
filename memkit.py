#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""memkit — 跨 harness 记忆内核（纯本地 / LLM 增强双档，零第三方依赖）

设计来源与取舍（详见 docs/architecture.md）：
  · 格式    照搬 Claude Code auto memory：一记忆一文件 + frontmatter + [[name]] 互链 + MEMORY.md 指针
  · 检索    SQLite FTS5 + 中文 bigram + 激活衰减（fish-memory 半衰期）+ 元数据加权 + MMR 去冗余
  · 强化    StrataGate 教训：检索命中不加分，只有被答案实际采用（adopt）才强化
  · 治理    ascrm/dsh-memory 信任状态机 candidate/verified/disputed/superseded + audit.jsonl
  · 边界    DSH-Mem0 教训：自动操作只动自己写的、不碰 pinned、先出预览
  · 纪律    prime-memory 教训：注入有硬预算、超时跳过、分层路由
  · 存储    fish-memory 教训：按「库根」共享而非按会话隔离

两种运行档：
  local  零 LLM：只接受显式写入，纯公式打分
  llm    LLM 增强：由宿主 agent 提议候选（ingest），内核只做校验/去重/冲突/脱敏

用法：
  python memkit.py --root <dir> <command>
  子命令：add ingest search read list adopt delete brief index export-rules doctor stats selftest mcp
"""

from __future__ import annotations

import argparse
import hashlib
import math
import json
import os
import re
import sqlite3
import sys
import time
import unicodedata
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------- 常量与默认值

VERSION = "0.4.1"
MEM_TYPES = ("fact", "decision", "pitfall", "scene", "profile", "rule", "topic")
STATUSES = ("candidate", "verified", "disputed", "superseded")

# 半衰期（天）：决策与踩坑衰减慢，事实衰减快
HALF_LIFE = {
    "decision": 730.0,
    "pitfall": 365.0,
    "rule": 3650.0,
    "profile": 3650.0,
    "scene": 120.0,
    "fact": 90.0,
    "topic": 30.0,
}

DEFAULT_CONFIG = {
    "mode": "local",              # local | llm
    "core_budget_bytes": 2048,    # 常驻层字节预算
    "recall_budget_bytes": 4096,  # 召回层字节预算
    "recall_top_k": 5,
    "mmr_lambda": 0.75,           # 1.0 = 纯相关度，越小越去冗余
    "dup_threshold": 0.85,        # bigram Jaccard 判重阈值
    "export_min_adopt": 3,        # 升格为规则所需采用次数
    "redact": True,
}


# ---------------------------------------------------------------- 工具函数

def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(s: str | None) -> datetime | None:
    if not s:
        return None
    s = s.strip()
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
ASCII_WORD_RE = re.compile(r"[a-z0-9_]+")


def tokenize(text: str) -> list[str]:
    """ASCII 分词 + CJK 二元组。无第三方分词库，避免原生编译依赖。"""
    if not text:
        return []
    low = text.lower()
    tokens = ASCII_WORD_RE.findall(low)
    # CJK 连续段切 bigram（单字段保留单字）
    for run in re.findall(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+", low):
        if len(run) == 1:
            tokens.append(run)
        else:
            tokens.extend(run[i:i + 2] for i in range(len(run) - 1))
    return tokens


def bigrams(text: str) -> set[str]:
    return set(tokenize(text))


def jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


# 密钥值的字符边界：不能只用 \S+——中文标点与汉字不是空白，会被整段吞掉（静默丢正文）。
# 排除：空白 · CJK 标点(U+3000-303F) · 汉字(U+4E00-9FFF) · 全角符号(U+FF00-FFEF) · 常见句读符号
_VALUE = r"""[^\s\u3000-\u303f\u4e00-\u9fff\uff00-\uffef,;'"()\[\]<>]+"""

SECRET_PATTERNS = [
    (re.compile(r"(?i)\b(password|passwd|pwd)\s*[=:]\s*" + _VALUE), r"\1=<redacted>"),
    (re.compile(r"(?i)\b(api[_-]?key|apikey|token|secret)\s*[=:]\s*" + _VALUE), r"\1=<redacted>"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"), "<redacted-private-key>"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "<redacted-aws-key>"),
    (re.compile(r"\b[a-zA-Z0-9_\-]{32,}\b(?=\s|$)"), lambda m: m.group(0) if not _looks_like_secret(m.group(0)) else "<redacted-long-token>"),
]


def _looks_like_secret(s: str) -> bool:
    """长串且混合大小写+数字才算密钥，避免误伤路径/哈希名。"""
    has_d = any(c.isdigit() for c in s)
    has_u = any(c.isupper() for c in s)
    has_l = any(c.islower() for c in s)
    return has_d and has_u and has_l and "/" not in s and "\\" not in s


def redact(text: str) -> str:
    out = text
    for pat, rep in SECRET_PATTERNS:
        out = pat.sub(rep, out)
    return out


def slugify(s: str) -> str:
    s = unicodedata.normalize("NFKD", s)
    s = re.sub(r"[^\w\-]+", "-", s, flags=re.UNICODE).strip("-").lower()
    s = re.sub(r"-{2,}", "-", s)
    return s[:60] or "memory"


def truncate_bytes(text: str, budget: int) -> str:
    """按 UTF-8 字节截断，不切坏多字节字符。"""
    if budget <= 0:
        return ""
    b = text.encode("utf-8")
    if len(b) <= budget:
        return text
    return b[:budget].decode("utf-8", errors="ignore")


def atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp{os.getpid()}")
    tmp.write_text(content, encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def _to_int(v: Any, default: int = 0) -> int:
    """frontmatter 数字字段容错：坏值降级为默认，不让整条记忆因一个字段报废。"""
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _valid_name(name: str) -> bool:
    """记忆名即文件名：拒绝路径分隔符与 ..，写读两向都过这里（信任边界）。"""
    return bool(name) and "/" not in name and "\\" not in name and ".." not in name


# ---------------------------------------------------------------- 数据模型

@dataclass
class Memory:
    name: str
    description: str
    body: str
    type: str = "fact"
    scope: str = "general"
    status: str = "candidate"
    importance: int = 3
    pinned: bool = False
    tags: list[str] = field(default_factory=list)
    created: str = ""
    modified: str = ""
    adopted: int = 0
    last_adopted: str | None = None
    refs: list[str] = field(default_factory=list)

    def to_markdown(self) -> str:
        fm = [
            "---",
            f"name: {self.name}",
            f"description: {_yaml_quote(self.description)}",
            f"type: {self.type}",
            f"scope: {self.scope}",
            f"status: {self.status}",
            f"importance: {self.importance}",
            f"pinned: {'true' if self.pinned else 'false'}",
            f"tags: [{', '.join(self.tags)}]",
            f"created: {self.created}",
            f"modified: {self.modified}",
            f"adopted: {self.adopted}",
            f"last_adopted: {self.last_adopted or 'null'}",
            "---",
            "",
            self.body.strip(),
            "",
        ]
        if self.refs:
            fm.append("## 关联")
            fm.extend(f"- [[{r}]]" for r in self.refs)
            fm.append("")
        return "\n".join(fm)

    @staticmethod
    def from_markdown(text: str, fallback_name: str) -> "Memory":
        meta: dict[str, Any] = {}
        body = text
        if text.startswith("---"):
            parts = text.split("---", 2)
            if len(parts) >= 3:
                raw, body = parts[1], parts[2]
                for line in raw.splitlines():
                    if ":" not in line:
                        continue
                    k, v = line.split(":", 1)
                    meta[k.strip()] = v.strip()
        refs = re.findall(r"\[\[([^\]]+)\]\]", body)
        return Memory(
            name=str(meta.get("name") or fallback_name),
            description=_unquote(str(meta.get("description", ""))),
            body=body.strip(),
            type=str(meta.get("type", "fact")),
            scope=str(meta.get("scope", "general")),
            status=str(meta.get("status", "candidate")),
            importance=max(1, min(5, _to_int(meta.get("importance"), 3))),
            pinned=str(meta.get("pinned", "false")).lower() == "true",
            tags=[t.strip() for t in str(meta.get("tags", "")).strip("[]").split(",") if t.strip()],
            created=str(meta.get("created", "")) or iso(now_utc()),
            modified=str(meta.get("modified", "")) or iso(now_utc()),
            adopted=_to_int(meta.get("adopted"), 0),
            last_adopted=None if str(meta.get("last_adopted", "null")) in ("null", "None", "") else str(meta.get("last_adopted")),
            refs=refs,
        )


def _yaml_quote(s: str) -> str:
    if not s:
        return '""'
    if re.search(r"[:#\[\]{}'\"]", s) or s.strip() != s:
        return '"' + s.replace('"', '\\"') + '"'
    return s


def _unquote(s: str) -> str:
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] == '"':
        return s[1:-1].replace('\\"', '"')
    return s


# ---------------------------------------------------------------- 内核

class Store:
    def __init__(self, root: Path, config: dict[str, Any] | None = None):
        self.root = Path(root).expanduser().resolve()
        self.cfg = dict(DEFAULT_CONFIG)
        if config:
            self.cfg.update(config)
        self.mem_dir = self.root / "memories"
        self.index_dir = self.root / ".index"
        self.audit_dir = self.root / ".audit"
        self.trash_dir = self.root / ".trash"
        for d in (self.mem_dir, self.index_dir, self.audit_dir, self.trash_dir):
            d.mkdir(parents=True, exist_ok=True)
        self.db_path = self.index_dir / "memkit.db"
        self.parse_errors: list[str] = []
        self._derived_refreshing = False

    # ---- 路径
    def path_of(self, name: str, type_: str | None = None) -> Path:
        if type_:
            return self.mem_dir / type_ / f"{name}.md"
        hits = list(self.mem_dir.glob(f"*/{name}.md"))
        if hits:
            return hits[0]
        return self.mem_dir / "fact" / f"{name}.md"

    # ---- 审计
    def audit(self, action: str, name: str, extra: dict | None = None) -> None:
        rec = {"ts": iso(now_utc()), "action": action, "name": name}
        if extra:
            rec.update(extra)
        p = self.audit_dir / "audit.jsonl"
        with p.open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    # ---- 索引
    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=5000")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS mem(
                    name TEXT PRIMARY KEY,
                    type TEXT, scope TEXT, status TEXT,
                    importance INTEGER, pinned INTEGER,
                    adopted INTEGER, last_adopted TEXT, modified TEXT,
                    description TEXT, search_text TEXT
                );
                CREATE VIRTUAL TABLE IF NOT EXISTS mem_fts USING fts5(
                    name UNINDEXED, search_text, tokenize='unicode61'
                );
                CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
                """
            )
        except sqlite3.Error:
            conn.close()   # 不关就锁住坏库文件，重建路径 unlink 会 WinError 32
            raise
        return conn

    def rebuild_index(self) -> int:
        try:
            return self._rebuild_index()
        except sqlite3.DatabaseError:
            # 索引是派生缓存：库文件坏了就扔掉重建，不让用户面对一个读不了的缓存
            for suffix in ("", "-wal", "-shm"):
                Path(str(self.db_path) + suffix).unlink(missing_ok=True)
            return self._rebuild_index()

    def _rebuild_index(self) -> int:
        files = list(self.mem_dir.glob("*/*.md"))
        conn = self._conn()
        try:
            conn.execute("DELETE FROM mem")
            conn.execute("DELETE FROM mem_fts")
            n = 0
            for m in self.all_memories():
                self._index_one(conn, m)
                n += 1
            # 记录扫描到的文件数（含解析失败的）：外部删除靠计数对账暴露，mtime 看不到"消失"
            conn.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('file_count',?)", (str(len(files)),))
            conn.commit()
            return n
        finally:
            conn.close()

    def _index_one(self, conn: sqlite3.Connection, m: Memory) -> None:
        search_text = " ".join(tokenize(" ".join([m.name.replace("-", " "), m.description, m.body, " ".join(m.tags)])))
        conn.execute(
            "INSERT OR REPLACE INTO mem(name,type,scope,status,importance,pinned,adopted,last_adopted,modified,description,search_text)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (m.name, m.type, m.scope, m.status, m.importance, int(m.pinned),
             m.adopted, m.last_adopted or "", m.modified, m.description, search_text),
        )
        conn.execute("DELETE FROM mem_fts WHERE name=?", (m.name,))
        conn.execute("INSERT INTO mem_fts(name, search_text) VALUES(?,?)", (m.name, search_text))

    def _index_mtime(self) -> float:
        if not self.db_path.exists():
            return 0.0
        t = self.db_path.stat().st_mtime
        wal = Path(str(self.db_path) + "-wal")
        if wal.exists():
            t = max(t, wal.stat().st_mtime)   # WAL 模式下主库 mtime 可能不动
        return t

    def _newest_mem_mtime(self) -> float:
        return max((p.stat().st_mtime for p in self.mem_dir.glob("*/*.md")), default=0.0)

    def ensure_fresh(self) -> bool:
        """派生视图（SQLite 索引 / MEMORY.md / INJECT.md）与 memories/ 对齐，返回是否重建过。

        覆盖两类变化源，做到"无需手动刷新"：
          · 工具自身写入（save/adopt/ingest/delete）——写入路径已即时对齐；
          · 外部手改/删除文件——下一次读入口（search/brief/list/read/mcp 调用）自愈。
        检测手段：mtime 看"改没改"，meta.file_count 看"删没删"（文件消失不改 mtime）。
        """
        if self._derived_refreshing:
            return False
        self._derived_refreshing = True
        try:
            files = list(self.mem_dir.glob("*/*.md"))
            newest = max((p.stat().st_mtime for p in files), default=0.0)
            changed = False

            stale = (not self.db_path.exists()) or newest > self._index_mtime()
            if not stale:
                try:
                    conn = self._conn()
                    row = conn.execute("SELECT v FROM meta WHERE k='file_count'").fetchone()
                    conn.close()
                    stale = row is None or row[0] != str(len(files))
                except sqlite3.Error:
                    stale = True
            if stale:
                self.rebuild_index()
                changed = True

            md = self.root / "MEMORY.md"
            if newest > 0 and (changed or not md.exists() or newest > md.stat().st_mtime):
                self.write_memory_md()
                changed = True

            inj = self.root / "INJECT.md"
            if inj.exists() and (changed or newest > inj.stat().st_mtime):
                self._refresh_static()
                changed = True
            return changed
        finally:
            self._derived_refreshing = False

    # ---- CRUD
    def all_memories(self) -> list[Memory]:
        """解析全部记忆文件。坏文件不静默丢：进 self.parse_errors，由 doctor 报出来。"""
        out: list[Memory] = []
        self.parse_errors = []
        for p in sorted(self.mem_dir.glob("*/*.md")):
            try:
                out.append(Memory.from_markdown(p.read_text(encoding="utf-8"), p.stem))
            except Exception as e:
                self.parse_errors.append(f"{p.relative_to(self.root)}: {e}")
        return out

    def get(self, name: str) -> Memory | None:
        if not _valid_name(name):
            return None
        p = self.path_of(name)
        if not p.exists():
            return None
        return Memory.from_markdown(p.read_text(encoding="utf-8"), p.stem)

    def save(self, m: Memory, refresh: bool = True) -> Path:
        if not _valid_name(m.name):
            raise ValueError(f"invalid memory name: {m.name!r}")
        if m.type not in MEM_TYPES:
            m.type = "fact"
        if m.status not in STATUSES:
            m.status = "candidate"
        m.importance = max(1, min(5, _to_int(m.importance, 3)))
        d = (m.description or "").strip()
        m.description = d.splitlines()[0][:200] if d else ""   # 全空白时 [0] 会越界
        # 脱敏：所有写入路径单点过守
        if self.cfg.get("redact", True):
            m.body = redact(m.body)
            m.description = redact(m.description)
        m.modified = iso(now_utc())
        if not m.created:
            m.created = m.modified
        p = self.mem_dir / m.type / f"{m.name}.md"
        self._drop_stale_type_copies(m.name, m.type)
        atomic_write(p, m.to_markdown())
        if refresh:
            self._refresh_static()
        conn = self._conn()
        try:
            self._index_one(conn, m)
            conn.commit()
        finally:
            conn.close()
        if refresh:
            self.write_memory_md()
        self.audit("save", m.name, {"type": m.type, "status": m.status})
        return p

    def _drop_stale_type_copies(self, name: str, type_: str) -> None:
        """同名记忆换 type 时清掉旧目录副本。

        旧写法判断的是新路径自身父目录（p.parent.name != m.type 恒假），属死条件：
        改 type 会留下两个同名文件 → all_memories 双份、MEMORY.md 重复、检索重复。
        """
        for old in self.mem_dir.glob(f"*/{name}.md"):
            if old.parent.name != type_:
                old.unlink()

    def find_similar(self, body: str, type_: str | None = None, scope: str | None = None) -> tuple[Memory | None, float]:
        target = bigrams(body)
        best, best_score = None, 0.0
        for m in self.all_memories():
            if type_ and m.type != type_:
                continue
            if scope and m.scope != scope:
                continue
            s = jaccard(target, bigrams(m.body))
            if s > best_score:
                best, best_score = m, s
        return best, best_score

    # ---- 检索
    def search(self, query: str, k: int | None = None, type_: str | None = None,
               scope: str | None = None, include_superseded: bool = False,
               touch: bool = True) -> list[dict[str, Any]]:
        """检索不强化记忆（StrataGate 教训）：命中只记录，adopt 才强化。"""
        k = k or int(self.cfg["recall_top_k"])
        self.ensure_fresh()
        toks = tokenize(query)
        if not toks:
            return []
        expr = " OR ".join(f'"{t}"' for t in toks)
        sql = ("SELECT m.name,m.type,m.scope,m.status,m.importance,m.pinned,m.adopted,"
               "m.last_adopted,m.modified,m.description,m.search_text, bm25(mem_fts) AS rank "
               "FROM mem_fts JOIN mem m ON m.name = mem_fts.name WHERE mem_fts MATCH ?")
        params: list[Any] = [expr]
        if type_:
            sql += " AND m.type=?"
            params.append(type_)
        if scope:
            sql += " AND m.scope=?"
            params.append(scope)
        if not include_superseded:
            sql += " AND m.status != 'superseded'"
        sql += " ORDER BY rank LIMIT ?"
        params.append(max(k * 4, 20))

        conn = self._conn()
        try:
            rows = conn.execute(sql, params).fetchall()
            idf = self._idf(toks, conn)
        except sqlite3.OperationalError:
            return []
        finally:
            conn.close()

        now = now_utc()
        # SQLite bm25() 返回负值且越负越相关 → 取相反数再按结果集最大值归一化。
        # 必须归一化：bm25 绝对值随文档集规模漂移（实测约 1e-6 量级），直接当权重会让排序退化为纯元数据权重。
        raw_bm = {r[0]: max(0.0, -float(r[-1])) for r in rows}
        max_bm = max(raw_bm.values()) if raw_bm else 0.0

        scored: list[tuple[float, dict[str, Any]]] = []
        for r in rows:
            name, mtype, mscope, status, imp, pinned, adopted, last_ad, mod, desc, stext, rank = r
            body_tokens = set(str(stext or "").split())
            rel_bm = (raw_bm[name] / max_bm) if max_bm > 0 else 0.0
            # IDF 加权覆盖度：CJK bigram 让通用词重复命中，独有运维术语必须能被抬起来
            denom = sum(idf.get(t, 0.0) for t in toks) or 1.0
            cov = sum(idf.get(t, 0.0) for t in toks if t in body_tokens) / denom
            rel = 0.55 * rel_bm + 0.45 * cov
            # 激活衰减（半衰期按类型）
            ref_dt = parse_iso(last_ad) or parse_iso(mod) or now
            age_days = max(0.0, (now - ref_dt).total_seconds() / 86400.0)
            hl = HALF_LIFE.get(mtype, 90.0)
            decay = 0.5 ** (age_days / hl)
            # 元数据加权
            imp_w = 0.6 + 0.4 * (int(imp) / 5.0)
            adopt_w = 1.0 + 0.25 * min(int(adopted or 0), 8)   # 采用才强化
            pin_w = 1.35 if pinned else 1.0
            status_w = {"verified": 1.2, "candidate": 1.0, "disputed": 0.5}.get(status, 1.0)
            score = rel * decay * imp_w * adopt_w * pin_w * status_w
            scored.append((score, {
                "name": name, "type": mtype, "scope": mscope, "status": status,
                "importance": int(imp), "pinned": bool(pinned), "adopted": int(adopted or 0),
                "modified": mod, "description": desc,
                "score": round(score, 4), "rel": round(rel, 4),
                "decay": round(decay, 4),
            }))

        scored.sort(key=lambda x: -x[0])
        picked = self._mmr(scored, k)
        if touch:
            self.audit("recall", "-", {"query_digest": hashlib.sha256(query.encode()).hexdigest()[:16],
                                       "hits": [p["name"] for p in picked]})
        return picked

    def _idf(self, toks: list[str], conn: sqlite3.Connection) -> dict[str, float]:
        """IDF 用 SQLite 自身的 LIKE 统计，避免把全部文档读进内存。"""
        total = conn.execute("SELECT COUNT(*) FROM mem").fetchone()[0] or 1
        out: dict[str, float] = {}
        for t in set(toks):
            df = conn.execute("SELECT COUNT(*) FROM mem WHERE search_text LIKE ?", (f"% {t} %",)).fetchone()[0]
            if df == 0:
                df = conn.execute("SELECT COUNT(*) FROM mem WHERE search_text LIKE ?",
                                  (f"%{t}%",)).fetchone()[0]
            out[t] = math.log(1.0 + (total - df + 0.5) / (df + 0.5))
        return out

    def _mmr(self, scored: list[tuple[float, dict]], k: int) -> list[dict]:
        """无需向量的 MMR：用 bigram 相似度做冗余惩罚。"""
        lam = float(self.cfg["mmr_lambda"])
        bodies: dict[str, set[str]] = {}
        for _, d in scored:
            m = self.get(d["name"])
            bodies[d["name"]] = bigrams((m.body if m else "") + " " + d.get("description", ""))
        selected: list[dict] = []
        pool = list(scored)
        while pool and len(selected) < k:
            best_i, best_val = 0, -1e9
            for i, (score, d) in enumerate(pool):
                red = max((jaccard(bodies[d["name"]], bodies[s["name"]]) for s in selected), default=0.0)
                val = lam * score - (1 - lam) * red
                if val > best_val:
                    best_i, best_val = i, val
            selected.append(pool.pop(best_i)[1])
        return selected

    # ---- 采用强化
    def adopt(self, names: list[str]) -> int:
        n = 0
        ts = iso(now_utc())
        for name in names:
            m = self.get(name)
            if not m:
                continue
            m.adopted += 1
            m.last_adopted = ts
            if m.status == "candidate" and m.adopted >= 2:
                m.status = "verified"      # 被实际采用 2 次 → 自动升 verified
            self.save(m, refresh=False)
            self.audit("adopt", name, {"adopted": m.adopted, "status": m.status})
            n += 1
        if n:
            self._refresh_static()
            self.write_memory_md()
        return n

    # ---- 删除（软删除：移入 .trash/，派生视图同步刷新）
    def delete(self, name: str) -> bool:
        if not _valid_name(name):
            return False
        p = self.path_of(name)
        if not p.exists():
            return False
        ts = now_utc().strftime("%Y%m%d%H%M%S")
        dest = self.trash_dir / f"{ts}-{p.parent.name}-{p.name}"
        p.rename(dest)
        conn = self._conn()
        try:
            for key in {name, p.stem}:
                conn.execute("DELETE FROM mem WHERE name=?", (key,))
                conn.execute("DELETE FROM mem_fts WHERE name=?", (key,))
            conn.commit()
        finally:
            conn.close()
        self._refresh_static()
        self.write_memory_md()
        self.audit("delete", name, {"trash": dest.name})
        return True

    def _unique_name(self, base: str) -> str:
        """冲突命名：-v2、-v3… 撞已有文件就加号。固定 -v2/-new 会覆盖既有记忆（数据丢失）。"""
        n = 2
        cand = f"{base}-v2"
        while any(self.mem_dir.glob(f"*/{cand}.md")):
            n += 1
            cand = f"{base}-v{n}"
        return cand

    # ---- MEMORY.md 索引
    def write_memory_md(self) -> Path:
        lines = ["# MEMORY", "",
                 f"> 自动生成于 {iso(now_utc())} · 条目数由 memkit 维护，手改会被覆盖 · 详情见 memories/<type>/<name>.md", ""]
        by_type: dict[str, list[Memory]] = {}
        for m in self.all_memories():
            by_type.setdefault(m.type, []).append(m)
        for t in MEM_TYPES:
            items = sorted(by_type.get(t, []), key=lambda x: (-x.importance, x.name))
            if not items:
                continue
            lines.append(f"## {t}")
            lines.append("")
            for m in items:
                flag = "📌" if m.pinned else ""
                st = {"verified": "✅", "candidate": "·", "disputed": "⚠️", "superseded": "✖"}.get(m.status, "·")
                lines.append(f"- {st}{flag} **[{m.name}](memories/{m.type}/{m.name}.md)** — {m.description}")
            lines.append("")
        p = self.root / "MEMORY.md"
        atomic_write(p, "\n".join(lines))
        return p

    # ---- 注入（核心层 + 召回层）
    def brief(self, query: str | None = None) -> str:
        self.ensure_fresh()
        core_budget = int(self.cfg["core_budget_bytes"])
        recall_budget = int(self.cfg["recall_budget_bytes"])
        core_parts: list[str] = []

        items = self.all_memories()   # 一次扫描（原三路各扫一遍全库）
        pinned = [m for m in items if m.pinned and m.status != "superseded"]
        rules = [m for m in items if m.type == "rule" and m.status == "verified" and not m.pinned]
        profile = [m for m in items if m.type == "profile" and m.status != "superseded"]
        core_pool = pinned + sorted(rules, key=lambda x: -x.importance) + sorted(profile, key=lambda x: -x.importance)

        used = 0
        for m in core_pool:
            one = f"- [{m.type}] {m.name}: {m.description}"
            b = len(one.encode("utf-8")) + 1
            if used + b > core_budget:
                break
            core_parts.append(one)
            used += b

        out = []
        if core_parts:
            out.append("<!-- memkit:core -->")
            out.append("## 常驻记忆（核心层）")
            out.extend(core_parts)
            out.append("")

        if query:
            hits = self.search(query, touch=False)
            if hits:
                out.append("<!-- memkit:recall -->")
                out.append("## 相关记忆（召回层 · 按需，不一定充分）")
                rb = 0
                for h in hits:
                    m = self.get(h["name"])
                    head = f"- [{h['type']}/{h['status']}] **{h['name']}** — {h['description']}"
                    snippet = truncate_bytes((m.body if m else "").replace("\n", " "), 240)
                    block = head + ("\n  " + snippet if snippet else "")
                    b = len(block.encode("utf-8")) + 1
                    if rb + b > recall_budget:
                        break
                    out.append(block)
                    rb += b
                out.append("")
                out.append("> 用法纪律：以上仅为候选证据。若不足以回答，明确说「记忆不足」并继续检索；"
                           "只有被最终答案实际采用时才调用 memory_adopt 强化。")
        return "\n".join(out)

    # ---- 静态文件通道：给不支持 MCP 的宿主用的只读注入块
    def _refresh_static(self) -> None:
        """已存在则同步刷新；不存在则跳过。

        ponytail: "存在才刷" 而非"永远刷"——没启用文件通道的用户不该被塞一个多余文件。
        代价：换了 --query 渲染的注入块会被常驻层视图覆盖，需自行重新生成。升级路径：按据 query 指纹分别保存。
        """
        p = self.root / "INJECT.md"
        if not p.exists():
            return
        # brief() 内部会调 ensure_fresh()；置位防回环（自身渲染期间不再触发派生刷新）
        was = self._derived_refreshing
        self._derived_refreshing = True
        try:
            atomic_write(p, self.brief_static())
        finally:
            self._derived_refreshing = was

    def brief_static(self, query: str | None = None, entry: str = "memkit.py") -> str:
        """把 brief() 渲染成可被任意宿主自动加载的 Markdown 文件内容。

        与 MCP 通道的区别：静态文件**只能读、不能写**。所以尾部纪律必须改成
        「要写入请走 CLI 或 MCP」，否则模型会以为改这个文件就生效，实际下次生成即被覆盖。
        """
        body = self.brief(query).strip()
        head = [
            "<!-- memkit:static · 由 `memkit brief --static` 生成 · 手改会被覆盖 -->",
            "# 跨会话记忆（静态注入通道）",
            "",
            f"> 事实源：`memories/` 下的 Markdown 文件（一记忆一文件）。本文件只是渲染视图。",
            f"> 重新生成：`python {entry} brief --static --out <本文件>`",
            "",
        ]
        tail = [
            "",
            "---",
            "",
            "## 本通道的读写边界",
            "",
            "| 能力 | 是否可用 | 方式 |",
            "|---|---|---|",
            "| 读记忆 | ✅ 就是上面的内容 | 无需动作 |",
            "| 写记忆 | ❌ 不可手改本文件 | 走 CLI 或 MCP（见下） |",
            "| 检索更多 | ❌ 静态块只有预渲染部分 | 走 CLI `search` 或 MCP `memory_search` |",
            "| 强化权重 | ❌ | 走 CLI `adopt` 或 MCP `memory_adopt` |",
            "",
            "```bash",
            f"# 写入（治权在 CLI，本文件不含写入能力）",
            f"python {entry} add --name <名> --description '<一行摘要>' --type <fact|decision|pitfall|scene|profile|rule|topic>",
            f"# 检索更多",
            f"python {entry} search '<查询词>'",
            f"# 标记采用（唯一强化通道）",
            f"python {entry} adopt <名字>",
            "```",
            "",
            "## 使用纪律",
            "",
            "1. 回答涉及历史决策/踩坑/环境事实前，先用上面已有内容；不足则走 CLI/MCP 检索。",
            "2. 仍不足就明说「记忆不足」，不要凭训练数据编造环境事实。",
            "3. 只有被最终答案**实际采用**的记忆才 `adopt`；检索命中不算。",
            "4. 遇到新决策/根因/被否方案，主动 `add` 写入。",
        ]
        return "\n".join(head + [body] + tail) if body else "\n".join(head + ["_（当前无可用记忆）_"] + tail)

    # ---- 导出规则草案
    def export_rules(self, min_adopt: int | None = None) -> list[dict[str, Any]]:
        min_adopt = int(self.cfg["export_min_adopt"]) if min_adopt is None else min_adopt
        out = []
        for m in self.all_memories():
            if m.type == "rule" or m.status == "superseded":
                continue
            if m.adopted >= min_adopt or (m.pinned and m.importance >= 4):
                out.append({
                    "name": m.name, "type": m.type, "scope": m.scope,
                    "adopted": m.adopted, "importance": m.importance,
                    "rule_draft": f"{m.description}" + (f" —— {m.body.splitlines()[0][:160]}" if m.body else ""),
                    "source": f"memories/{m.type}/{m.name}.md",
                })
        return sorted(out, key=lambda x: (-x["adopted"], -x["importance"]))

    # ---- 自检
    def doctor(self) -> dict[str, Any]:
        problems: list[str] = []
        stats = {"memories": 0, "by_type": {}, "by_status": {}, "index_rows": 0}
        for m in self.all_memories():
            stats["memories"] += 1
            stats["by_type"][m.type] = stats["by_type"].get(m.type, 0) + 1
            stats["by_status"][m.status] = stats["by_status"].get(m.status, 0) + 1
            for r in m.refs:
                if self.get(r) is None:
                    problems.append(f"dangling link: {m.name} -> [[{r}]]")
        for e in self.parse_errors:
            problems.append(f"unreadable: {e}")
        try:
            conn = self._conn()
            stats["index_rows"] = conn.execute("SELECT COUNT(*) FROM mem").fetchone()[0]
            fts = conn.execute("SELECT COUNT(*) FROM mem_fts").fetchone()[0]
            conn.close()
            if fts != stats["index_rows"]:
                problems.append(f"index mismatch: mem={stats['index_rows']} fts={fts}")
            if stats["index_rows"] != stats["memories"]:
                problems.append(f"index stale: files={stats['memories']} index={stats['index_rows']} → 运行 index")
        except sqlite3.Error as e:
            problems.append(f"index error: {e}")
        stats["db_bytes"] = self.db_path.stat().st_size if self.db_path.exists() else 0

        # 派生视图新鲜度：宿主读到旧视图时没有任何报错，必须在这里可见。
        # ponytail: 只比对"最新记忆 mtime > 视图 mtime"，不做内容哈希——文件系统精度足够，省一次全量渲染。
        newest = self._newest_mem_mtime()
        if newest > 0:
            md = self.root / "MEMORY.md"
            if not md.exists() or newest > md.stat().st_mtime:
                problems.append("MEMORY.md stale/missing → 运行 index")
            inj = self.root / "INJECT.md"
            if inj.exists() and newest > inj.stat().st_mtime:
                problems.append("static stale: INJECT.md 落后于 memories（宿主会读到旧记忆）→ 运行 brief --static")

        stats["problems"] = problems
        stats["ok"] = not problems
        return stats


# ---------------------------------------------------------------- ingest（LLM 增强档的校验入口）

def ingest(store: Store, payload: list[dict[str, Any]], auto_verify: bool = False) -> dict[str, Any]:
    """宿主 agent 提议候选 → 内核校验/去重/冲突/脱敏。local 档也可用（等于批量手动写）。

    同名已存在时的三分支（相似度一律对"同名旧条目"算，不许拿别的记忆的相似度当合并依据）：
      1. 新文 ~ 同名旧文 ≥ 阈值      → 合并更新（幂等：同一 payload 重放走这里）
      2. 新文 ~ 其他记忆 ≥ 阈值      → 报 duplicate，不动同名旧条目（防张冠李戴）
      3. 其余                        → 旧条目 superseded + 新条目落不撞名的 -vN
    """
    report: dict[str, Any] = {"added": [], "duplicates": [], "superseded": [], "rejected": []}
    dup = float(store.cfg["dup_threshold"])
    for item in payload:
        try:
            body = str(item.get("body") or "").strip()
            desc = str(item.get("description") or "").strip()
            if not body and not desc:
                report["rejected"].append({"reason": "empty", "item": item})
                continue
            type_ = str(item.get("type") or "fact")
            if type_ not in MEM_TYPES:
                report["rejected"].append({"reason": f"bad type {type_}", "item": item})
                continue
            scope = str(item.get("scope") or "general")
            name = slugify(str(item.get("name") or desc or body[:40]))

            existing = store.get(name)
            sim, score = store.find_similar(body or desc, type_=type_, scope=scope)

            if existing is None:
                if sim is not None and score >= dup:
                    report["duplicates"].append({"name": sim.name, "similarity": round(score, 3)})
                    continue
                m = Memory(
                    name=name, description=desc or body.splitlines()[0][:120], body=body,
                    type=type_, scope=scope,
                    status="verified" if auto_verify else str(item.get("status") or "candidate"),
                    importance=_to_int(item.get("importance"), 3),
                    pinned=bool(item.get("pinned") or False),
                    tags=[str(t) for t in (item.get("tags") or [])],
                    created=iso(now_utc()),
                )
                store.save(m, refresh=False)
                report["added"].append(name)
                continue

            self_sim = jaccard(bigrams(body or desc), bigrams(existing.body))
            if self_sim >= dup:
                existing.body = body
                existing.description = desc or existing.description
                existing.importance = max(existing.importance, _to_int(item.get("importance"), 3))
                store.save(existing, refresh=False)
                report["duplicates"].append({"name": existing.name, "similarity": round(self_sim, 3), "merged": True})
            elif sim is not None and sim.name != existing.name and score >= dup:
                report["duplicates"].append({"name": sim.name, "similarity": round(score, 3),
                                             "conflicts_with": existing.name})
            else:
                existing.status = "superseded"
                store.save(existing, refresh=False)
                nm = Memory(
                    name=store._unique_name(name),
                    description=desc or body.splitlines()[0][:120], body=body, type=type_, scope=scope,
                    status="candidate", importance=_to_int(item.get("importance"), 3),
                    tags=[str(t) for t in (item.get("tags") or [])], refs=[existing.name],
                )
                store.save(nm, refresh=False)
                report["superseded"].append({"old": existing.name, "new": nm.name})
        except Exception as e:  # 单条失败不影响整批
            report["rejected"].append({"reason": f"exception: {e}", "item": item})
    # 批量收尾一次性刷新派生视图（逐条刷 = 每条全量重写 MEMORY.md/INJECT.md，O(N²)）
    store._refresh_static()
    store.write_memory_md()
    return report


# ---------------------------------------------------------------- MCP stdio server

TOOLS = [
    {
        "name": "memory_search",
        "description": "检索跨会话记忆（FTS5+衰减+MMR）。返回候选，不代表证据充分；不足时请继续检索或说明不确定。检索本身不会强化记忆。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "自然语言或关键词，中英文均可"},
                "k": {"type": "integer", "default": 5},
                "type": {"type": "string", "enum": list(MEM_TYPES)},
                "scope": {"type": "string"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "memory_read",
        "description": "按 name 读取一条记忆的完整原文。",
        "inputSchema": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]},
    },
    {
        "name": "memory_write",
        "description": "写入一条记忆。默认 candidate 状态；会被自动脱敏与判重（相似则合并）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "description": {"type": "string", "description": "一行摘要，进 MEMORY.md 索引"},
                "body": {"type": "string"},
                "type": {"type": "string", "enum": list(MEM_TYPES), "default": "fact"},
                "scope": {"type": "string", "default": "general"},
                "importance": {"type": "integer", "minimum": 1, "maximum": 5, "default": 3},
                "tags": {"type": "array", "items": {"type": "string"}},
                "pinned": {"type": "boolean", "default": False},
            },
            "required": ["description"],
        },
    },
    {
        "name": "memory_adopt",
        "description": "标记记忆被最终答案实际采用。只有采用才强化权重（检索命中不算）。",
        "inputSchema": {
            "type": "object",
            "properties": {"names": {"type": "array", "items": {"type": "string"}}},
            "required": ["names"],
        },
    },
    {
        "name": "memory_delete",
        "description": "删除一条记忆（移入 .trash/ 软删除），并自动刷新派生视图。名字不存在时 deleted=0。",
        "inputSchema": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]},
    },
    {
        "name": "memory_list",
        "description": "列出记忆（可按 type/scope/status 过滤）。",
        "inputSchema": {
            "type": "object",
            "properties": {"type": {"type": "string"}, "scope": {"type": "string"}, "status": {"type": "string"}},
        },
    },
    {
        "name": "memory_brief",
        "description": "返回可注入上下文的记忆块（核心层+召回层，带硬字节预算）。",
        "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}}},
    },
]


MCP_PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")


def _pick_protocol(client_ver: str | None) -> str:
    """协商协议版本：客户端给了就回它（同一大版本内向后兼容），否则回当前默认。"""
    if client_ver in MCP_PROTOCOLS:
        return client_ver
    return MCP_PROTOCOLS[0]


def mcp_serve(store: Store) -> None:
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(req, dict):
            continue
        rid = req.get("id")
        method = req.get("method", "")
        params = req.get("params") or {}
        is_notification = rid is None

        def send(result: Any, error: dict | None = None) -> None:
            if is_notification:
                return              # JSON-RPC 通知不带响应
            msg = {"jsonrpc": "2.0", "id": rid}
            if error:
                msg["error"] = error
            else:
                msg["result"] = result
            try:
                out.write(json.dumps(msg, ensure_ascii=False) + "\n")
                out.flush()
            except OSError:
                pass                # 客户端已断开：丢响应，别把双错抛出主循环

        try:
            if method == "initialize":
                send({
                    "protocolVersion": _pick_protocol(params.get("protocolVersion")),
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "memkit", "version": VERSION},
                    "instructions": (
                        "跨会话记忆。用法纪律：回答涉及历史决策/踩坑/环境事实前先 memory_search；"
                        "检索结果只是候选证据，不足时明说「记忆不足」并换词再搜，不要编造；"
                        "只有被最终答案实际采用的记忆才调 memory_adopt（检索命中也算采用是错的）。"
                    ),
                })
            elif method in ("notifications/initialized", "initialized", "notifications/cancelled"):
                continue
            elif method == "tools/list":
                send({"tools": TOOLS})
            elif method == "tools/call":
                name = params.get("name")
                args = params.get("arguments") or {}
                if not any(t["name"] == name for t in TOOLS):
                    send({"content": [{"type": "text", "text": f"unknown tool: {name}"}], "isError": True})
                    continue
                try:
                    store.ensure_fresh()   # 外部手改文件后的第一次调用即自愈派生视图
                    text = _dispatch_tool(store, name, args)
                    send({"content": [{"type": "text", "text": text}], "isError": False})
                except Exception as e:      # 工具内异常不终止服务循环
                    send({"content": [{"type": "text", "text": f"tool error: {e}"}], "isError": True})
            elif method == "ping":
                send({})
            elif method in ("resources/list", "prompts/list"):
                key = "resources" if method.startswith("resources") else "prompts"
                send({key: []})
            elif method in ("resources/templates/list",):
                send({"resourceTemplates": []})
            elif method == "logging/setLevel":
                send({})
            else:
                send(None, {"code": -32601, "message": f"method not found: {method}"})
        except Exception as e:
            send(None, {"code": -32000, "message": str(e)})


def _dispatch_tool(store: Store, name: str | None, args: dict[str, Any]) -> str:
    if name == "memory_search":
        hits = store.search(args.get("query", ""), k=int(args.get("k") or 5),
                            type_=args.get("type"), scope=args.get("scope"))
        return json.dumps(hits, ensure_ascii=False, indent=2)
    if name == "memory_read":
        m = store.get(args.get("name", ""))
        if not m:
            return json.dumps({"error": "not found"}, ensure_ascii=False)
        return m.to_markdown()
    if name == "memory_write":
        rep = ingest(store, [args])
        return json.dumps(rep, ensure_ascii=False, indent=2)
    if name == "memory_adopt":
        return json.dumps({"adopted": store.adopt(args.get("names") or [])}, ensure_ascii=False)
    if name == "memory_delete":
        return json.dumps({"deleted": int(store.delete(args.get("name", "")))}, ensure_ascii=False)
    if name == "memory_list":
        items = [{"name": m.name, "type": m.type, "scope": m.scope, "status": m.status,
                  "importance": m.importance, "adopted": m.adopted, "description": m.description}
                 for m in store.all_memories()
                 if (not args.get("type") or m.type == args["type"])
                 and (not args.get("scope") or m.scope == args["scope"])
                 and (not args.get("status") or m.status == args["status"])]
        return json.dumps(items, ensure_ascii=False, indent=2)
    if name == "memory_brief":
        return store.brief(args.get("query"))
    return json.dumps({"error": f"unknown tool {name}"}, ensure_ascii=False)


# ---------------------------------------------------------------- 自检（可运行 check）

def selftest() -> int:
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        st = Store(Path(td))
        fails: list[str] = []
        total = [0]

        def check(cond: bool, label: str) -> None:
            total[0] += 1
            if not cond:
                fails.append(label)

        # 1. 写入 + 索引
        st.save(Memory(name="swap-reclaim-root-cause", description="MongoDB swap 回收根因是 swappiness=1 且每日 18:00 回收",
                       body="内网 3 台 Ubuntu 服务器 swappiness=1，每日 18:00 定时回收 swap。根因是内核默认 60 导致频繁换页。",
                       type="pitfall", importance=5, tags=["mongo", "swap"]))
        st.save(Memory(name="wecom-webhook-key-rule", description="企微机器人以 key 区分项目而非群名",
                       body="不同项目使用不同机器人，key 是分类依据。", type="rule", importance=4, status="verified"))
        st.save(Memory(name="taboo-record-secret", description="脱敏检查", body="password=SuperSecret123 与 api_key: abcd1234", type="fact"))
        check(json.loads(json.dumps(st.doctor()))["memories"] == 3, "写入 3 条")

        # 2. 脱敏
        m = st.get("taboo-record-secret")
        check(m is not None and "SuperSecret123" not in m.body, "脱敏生效")

        # 2b. 脱敏不得吞掉中文后续正文（\S+ 边界缺陷回归）
        st.save(Memory(name="redact-cjk-boundary", description="脱敏边界",
                       body="连接串 password=Abc12345xyz，后续说明必须保留", type="fact"))
        m2 = st.get("redact-cjk-boundary")
        check(m2 is not None and "后续说明必须保留" in m2.body and "Abc12345xyz" not in m2.body,
              "脱敏按中文标点收边，只替换值不吞正文")
        # 2c. 故障注入：把值边界退回 \S+，2b 必须 FAIL（证明该断言真的会失败）
        _orig = SECRET_PATTERNS[0]
        SECRET_PATTERNS[0] = (re.compile(r"(?i)\b(password|passwd|pwd)\s*[=:]\s*\S+"), r"\1=<redacted>")
        try:
            broken = redact("连接串 password=Abc12345xyz，后续说明必须保留")
            injected_ok = "后续说明必须保留" not in broken
        finally:
            SECRET_PATTERNS[0] = _orig
        check(injected_ok, "故障注入对照：边界退回 \\S+ 时正文被吞（证明 2b 有效）")

        # 3. 中文检索
        hits = st.search("swap 回收 为什么", k=3, touch=False)
        check(len(hits) > 0 and hits[0]["name"] == "swap-reclaim-root-cause", "中文 bigram 检索命中首条")
        hits2 = st.search("企微 webhook 用哪个机器人", k=3, touch=False)
        check(len(hits2) > 0, "混合中英文检索有结果")

        # 4. 判重
        rep = ingest(st, [{"description": "MongoDB swap 回收根因是 swappiness=1 且每日 18:00 回收",
                           "body": "内网 3 台 Ubuntu 服务器 swappiness=1，每日 18:00 定时回收 swap。根因是内核默认 60 导致频繁换页。",
                           "type": "pitfall"}])
        check(not rep["added"] and rep["duplicates"], "重复内容被识别为 duplicate")

        # 5. 采用强化 + 自动升 verified
        st.adopt(["swap-reclaim-root-cause"])
        st.adopt(["swap-reclaim-root-cause"])
        m2 = st.get("swap-reclaim-root-cause")
        check(m2 is not None and m2.adopted == 2 and m2.status == "verified", "采用 2 次自动升 verified")

        # 6. 检索不强化（StrataGate 教训）
        before = st.get("swap-reclaim-root-cause").adopted
        st.search("swap", k=3, touch=False)
        check(st.get("swap-reclaim-root-cause").adopted == before, "检索命中不强化")

        # 7. MMR 去冗余：高度重复的两条不应同时占满 top2
        st.save(Memory(name="dup-a", description="交换分区回收一号", body="交换分区 回收 定时 18:00 swappiness", type="fact"))
        st.save(Memory(name="dup-b", description="交换分区回收二号", body="交换分区 回收 定时 18:00 swappiness", type="fact"))
        r = st.search("交换分区 回收", k=2, touch=False)
        check(len({x["name"] for x in r}) == 2, "top2 至少返回两条不同记忆")

        # 8. brief 预算
        b = st.brief("swap 回收")
        check("常驻记忆" in b and "相关记忆" in b, "brief 含核心层与召回层")
        check(len(b.encode("utf-8")) < 2048 + 4096 + 2000, "brief 未超预算")

        # 9. MEMORY.md 生成
        md = (Path(td) / "MEMORY.md").read_text(encoding="utf-8")
        check("swap-reclaim-root-cause" in md and "## pitfall" in md, "MEMORY.md 索引含条目")

        # 10. 索引可重建（删库后自动重建）
        (Path(td) / ".index" / "memkit.db").unlink()
        st2 = Store(Path(td))
        hits3 = st2.search("swap", k=3, touch=False)
        check(len(hits3) > 0, "删库后自动重建索引")

        # 11. 悬空链接检测
        st2.save(Memory(name="link-bad", description="x", body="见 [[not-exist]]", type="fact"))
        check(any("dangling" in p for p in st2.doctor()["problems"]), "悬空链接被发现")

        # 12. 规则导出
        st2.adopt(["swap-reclaim-root-cause"])
        rules = st2.export_rules(min_adopt=3)
        check(any(x["name"] == "swap-reclaim-root-cause" for x in rules), "高采用条目可导出规则草案")

        # 12b. 文件通道：静态注入块必须自证读写边界
        # 关键点不是"有内容"，而是"不许模型以为手改这个文件能生效"——静态通道只能读。
        stat_txt = st2.brief_static()
        check("memkit:static" in stat_txt and "常驻记忆" in stat_txt, "静态块含核心层与来源标记")
        check("写记忆" in stat_txt and "不可手改本文件" in stat_txt, "静态块声明写入不可用")
        check("memory_adopt" in stat_txt or "adopt" in stat_txt, "静态块指向 CLI/MCP 做强化")
        # 12c. 静态与动态必须同源：同一份 store 渲染出的核心层条目集合一致
        dyn_txt = st2.brief()
        core_stat = {ln for ln in stat_txt.splitlines() if ln.startswith("- [")}
        core_dyn = {ln for ln in dyn_txt.splitlines() if ln.startswith("- [")}
        check(core_stat and core_stat <= core_dyn, "静态块核心层与动态 brief 同源（不另造数据）")
        # 12d. 故障注入：让 brief_static 漏掉边界声明，12b 必须 FAIL
        _orig_static = Store.brief_static

        def _broken_static(self, query=None, entry="memkit.py"):
            return self.brief(query)

        Store.brief_static = _broken_static
        try:
            broken = st2.brief_static()
            injected = "不可手改本文件" not in broken and "常驻记忆" in broken
        finally:
            Store.brief_static = _orig_static
        check(injected, "故障注入对照：漏写边界声明时 12b 会失败（证明 12b 有效）")

        # 12e. 静态块自动随写入刷新（否则宿主读到旧记忆，且零报错）
        st4 = Store(Path(td) / "static")
        st4.save(Memory(name="s-first", description="首条", body="A", type="rule",
                        importance=5, status="verified", pinned=True))
        (Path(td) / "static" / "INJECT.md").write_text(st4.brief_static(), encoding="utf-8")
        check(not any("static stale" in p for p in st4.doctor()["problems"]), "生成后静态块视为新鲜")
        st4.save(Memory(name="s-second", description="第二条触发刷新", body="B", type="rule",
                        importance=5, status="verified", pinned=True))
        inj_txt = (Path(td) / "static" / "INJECT.md").read_text(encoding="utf-8")
        check("s-second" in inj_txt, "save 后静态块自动刷新（无需手动重跑 brief）")
        check(not any("static stale" in p for p in st4.doctor()["problems"]), "自动刷新后无过期告警")
        # 12f. 故障注入：关掉 _refresh_static，12e 必须 FAIL
        _orig_refresh = Store._refresh_static
        Store._refresh_static = lambda self: None
        try:
            st5 = Store(Path(td) / "static-off")
            st5.save(Memory(name="o-first", description="首条", body="A", type="rule",
                            importance=5, status="verified", pinned=True))
            (Path(td) / "static-off" / "INJECT.md").write_text(st5.brief_static(), encoding="utf-8")
            time.sleep(0.05)  # 文件系统 mtime 精度屏障（NTFS 可达 15ms；防止两次写同 mtime 使 stale 判定失效）
            st5.save(Memory(name="o-second", description="不刷新", body="B", type="rule",
                            importance=5, status="verified", pinned=True))
            stale = "o-second" not in (Path(td) / "static-off" / "INJECT.md").read_text(encoding="utf-8")
            detected = any("static stale" in p for p in st5.doctor()["problems"])
        finally:
            Store._refresh_static = _orig_refresh
        check(stale and detected, "故障注入对照：关掉自动刷新后 12e 失败且 doctor 报过期")

        # 13. 排序必须由文本相关度主导（回归 bm25 负值被钳平导致相关度恒为 1.0 的缺陷）
        # 语料构造成真实形态：通用词「系统日志」广泛出现，独有术语 zgqrareterm 只出现一次
        st3 = Store(Path(td) / "rank")
        for i in range(5):
            st3.save(Memory(name=f"bg-{i}", description=f"系统日志采集第{i}号", body=f"系统日志采集配置，系统日志轮转，系统日志级别 {i}。",
                            type="fact", importance=5, status="verified"))
        st3.save(Memory(name="hit-rare", description="zgqrareterm 独有术语说明",
                        body="zgqrareterm 的完整说明，同时提到系统日志。", type="fact", importance=1, status="candidate"))
        ranked = st3.search("zgqrareterm 系统日志", k=2, touch=False)
        check(ranked and ranked[0]["name"] == "hit-rare",
              f"稀有术语须压过通用词+高元数据权重（实得 {ranked[0]['name'] if ranked else 'none'}）")
        check(len(ranked) >= 2 and ranked[0]["rel"] > ranked[1]["rel"], "rel 分档生效（非恒 1.0）")

        # 13b. 故障注入：把 rel 抹平后上面那条应 FAIL → 证明断言真的有效
        orig = Store.search

        def broken(self, query, **kw):
            rows = orig(self, query, **kw)
            for r in rows:
                r["rel"] = 1.0
                r["score"] = r["score"] / max(r["rel"], 1e-9) * 1.0
            rows.sort(key=lambda x: (-x["importance"], x["name"]))
            return rows

        Store.search = broken
        try:
            degraded = st3.search("zgqrareterm 系统日志", k=2, touch=False)
            check(not (degraded and degraded[0]["name"] == "hit-rare"),
                  "故障注入下排序退化到元数据权重（对照通过）")
        finally:
            Store.search = orig

        # 12g. connect.py 文件通道：并入目标文档时必须保留人工内容（最高危行为）
        # 这条断言的价值在于"不许整文件覆盖"——目标是用户的 AGENTS.md，删了就是数据丢失。
        import subprocess as _sp
        conn_py = Path(__file__).resolve().parent / "connect.py"
        if conn_py.exists():
            d = Path(td) / "filechannel"
            d.mkdir(exist_ok=True)
            doc = d / "AGENTS.md"
            human = "# 项目文档\n\n人工写的内容必须保留。\n"
            doc.write_text(human, encoding="utf-8")
            env = dict(os.environ, MEMKIT_ROOT=str(Path(td) / "static"))
            r1 = _sp.run([sys.executable, str(conn_py), "file", str(doc), "--apply"],
                         capture_output=True, text=True, encoding="utf-8", env=env)
            t1 = doc.read_text(encoding="utf-8")
            check(r1.returncode == 0 and "人工写的内容必须保留" in t1 and "memkit:static:BEGIN" in t1,
                  "文件通道首次并入：追加且保留人工内容")
            r2 = _sp.run([sys.executable, str(conn_py), "file", str(doc), "--apply"],
                         capture_output=True, text=True, encoding="utf-8", env=env)
            t2 = doc.read_text(encoding="utf-8")
            check(r2.returncode == 0 and "refreshed" in r2.stdout
                  and t2.count("memkit:static:BEGIN") == 1 and "人工写的内容必须保留" in t2,
                  "文件通道重复执行：只刷新标记块，不重复追加、不删人工内容")
            # 12h. 故障注入：把 connect.py 的合并逻辑改成整文件覆盖，12g 的保留断言必须 FAIL
            # 真注入（改临时副本的源码再跑），不是另建文件假造——否则证明不了 12g 会失败。
            src = conn_py.read_text(encoding="utf-8")
            broken = src.replace(
                '    old = target.read_text(encoding="utf-8") if target.exists() else ""',
                '    old = ""  # 注入：装作目标不存在 → 退化为整文件覆盖',
                1,
            )
            doc3 = d / "AGENTS3.md"
            doc3.write_text(human, encoding="utf-8")
            if broken != src:
                bp = d / "connect_broken.py"
                bp.write_text(broken, encoding="utf-8")
                # 注入副本需与 memkit.py 同级才能被它 import；用复制不用 symlink（Windows 建软链要特权）
                mk_copy = d / "memkit.py"
                if not mk_copy.exists():
                    mk_copy.write_text(Path(__file__).read_text(encoding="utf-8"), encoding="utf-8")
                env3 = dict(env, MEMKIT_ROOT=str(Path(td) / "static"))
                _sp.run([sys.executable, str(bp), "file", str(doc3), "--apply"],
                        capture_output=True, text=True, encoding="utf-8", env=env3)
                lost = "人工写的内容必须保留" not in doc3.read_text(encoding="utf-8")
            else:
                # 注入点没命中说明 connect.py 源码被改过（合并逻辑换了写法），此时 12h 失去意义
                lost = False
                fails.append("12h 注入点未命中：connect.py 的 old= 读取行已变，需同步更新注入锚点")
        else:
            # connect.py 未随包安装 → 文件通道不可用，这是部署缺陷不是断言失败
            lost = False
            fails.append("connect.py 缺失：文件通道断言 12g/12h 无法执行（install.sh 未拷 connect.py？）")
        check(lost, "故障注入对照：退化为整文件覆盖时人工内容丢失（证明 12g 的保留断言有效）")

        # 14. MCP 协议协商与错误隔离
        import subprocess
        msgs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                        "clientInfo": {"name": "selftest", "version": "1"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
             "params": {"name": "memory_write", "arguments": {"description": "mcp 写入测试", "body": "mcp body"}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
             "params": {"name": "no_such_tool", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 5, "method": "resources/list"},
            {"jsonrpc": "2.0", "id": 6, "method": "ping"},
        ]
        proc = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), "--root", str(Path(td) / "mcp"), "mcp"],
            input="\n".join(json.dumps(m, ensure_ascii=False) for m in msgs) + "\n",
            capture_output=True, text=True, encoding="utf-8", timeout=60,
        )
        resp = {}
        for line in (proc.stdout or "").splitlines():
            try:
                o = json.loads(line)
                resp[o.get("id")] = o
            except json.JSONDecodeError:
                continue
        init = resp.get(1, {}).get("result", {})
        check(init.get("protocolVersion") == "2025-06-18", "MCP 协议版本按客户端协商回显")
        check(len(resp.get(2, {}).get("result", {}).get("tools", [])) == len(TOOLS), "tools/list 返回全部工具")
        check("added" in resp.get(3, {}).get("result", {}).get("content", [{}])[0].get("text", ""),
              "tools/call 写入成功")
        check(resp.get(4, {}).get("result", {}).get("isError") is True, "未知工具返回 isError 而非崩溃")
        check(resp.get(5, {}).get("result", {}).get("resources") == [], "resources/list 空实现不报错")
        check(resp.get(6, {}).get("id") == 6, "ping 有响应")
        check(proc.returncode == 0, f"MCP 进程正常退出 (rc={proc.returncode})")

        # 15. 改 type 不留孤儿文件（回归：save 的 type 迁移判断曾是恒假死条件）
        st6 = Store(Path(td) / "typechg")
        st6.save(Memory(name="mig", description="d", body="b", type="fact"))
        mm = st6.get("mig")
        mm.type = "decision"
        st6.save(mm)
        mig_files = [p.stem for p in (Path(td) / "typechg" / "memories").rglob("*.md")]
        check(mig_files.count("mig") == 1 and (Path(td) / "typechg" / "memories" / "decision" / "mig.md").exists(),
              "改 type 后只留新位置一个文件")
        # 15b. 故障注入：清孤儿逻辑置空 → 旧目录副本留下，15 必须 FAIL
        _orig_drop = Store._drop_stale_type_copies
        Store._drop_stale_type_copies = lambda self, name, type_: None
        try:
            st6b = Store(Path(td) / "typechg-off")
            st6b.save(Memory(name="mig2", description="d", body="b", type="fact"))
            mm2 = st6b.get("mig2")
            mm2.type = "decision"
            st6b.save(mm2)
            orphan = len(list((Path(td) / "typechg-off" / "memories").rglob("mig2.md"))) > 1
        finally:
            Store._drop_stale_type_copies = _orig_drop
        check(orphan, "故障注入对照：清孤儿置空时改 type 留下双份（证明 15 有效）")

        # 16. 全空白 description 不崩（splitlines()[0] 越界回归）
        try:
            st.save(Memory(name="ws-desc", description="  \t \n ", body="b"))
            ws_ok = True
        except Exception as e:
            ws_ok = False
            fails.append(f"空白 description 抛异常: {e}")
        check(ws_ok, "全空白 description 不抛异常")

        # 17. 冲突命名不覆盖已有记忆（回归：-v2/-new 固定名撞车 = 数据丢失）
        st7 = Store(Path(td) / "collide")
        bodies = ["版本一内容 AAAA 唯一标记", "版本二内容 BBBB 唯一标记", "版本三内容 CCCC 唯一标记"]
        for i, b in enumerate(bodies):
            ingest(st7, [{"name": "coll", "description": f"v{i + 1}", "body": b, "type": "fact"}])
        contents = "".join(p.read_text(encoding="utf-8") for p in (Path(td) / "collide" / "memories").rglob("*.md"))
        check(all(mark in contents for mark in ("AAAA", "BBBB", "CCCC")),
              "连续冲突命名不覆盖：三个版本内容都在")
        # 17b. 故障注入：_unique_name 退回固定 -v2 → 覆盖发生，17 必须 FAIL
        _orig_uniq = Store._unique_name
        Store._unique_name = lambda self, base: f"{base}-v2"
        try:
            st7b = Store(Path(td) / "collide-off")
            for i, b in enumerate(bodies):
                ingest(st7b, [{"name": "coll", "description": f"v{i + 1}", "body": b, "type": "fact"}])
            contents_b = "".join(p.read_text(encoding="utf-8") for p in (Path(td) / "collide-off" / "memories").rglob("*.md"))
            lost = not all(mark in contents_b for mark in ("AAAA", "BBBB", "CCCC"))
        finally:
            Store._unique_name = _orig_uniq
        check(lost, "故障注入对照：固定命名时版本内容被覆盖（证明 17 有效）")

        # 18. 新内容命中"别的"记忆时不张冠李戴（回归：拿 sim 的相似度去合 existing）
        st8 = Store(Path(td) / "misdirect")
        st8.save(Memory(name="alpha", description="alpha", body="alpha body about python logging", type="fact"))
        st8.save(Memory(name="beta", description="beta", body="beta body about python logging and more details", type="fact"))
        rep18 = ingest(st8, [{"name": "alpha", "description": "new", "body": "beta body about python logging and more details",
                              "type": "fact"}])
        alpha18 = st8.get("alpha")
        check(alpha18 is not None and alpha18.body.startswith("alpha body")
              and any(d.get("name") == "beta" and d.get("conflicts_with") == "alpha" for d in rep18["duplicates"]),
              "内容命中他人时只报冲突，不覆盖同名旧条目")

        # 19. 外部手改/删文件后读入口自愈（派生视图零手动刷新）
        st9 = Store(Path(td) / "extsync")
        st9.save(Memory(name="keep-one", description="常驻一", body="A", type="rule",
                        importance=5, status="verified", pinned=True))
        (Path(td) / "extsync" / "INJECT.md").write_text(st9.brief_static(), encoding="utf-8")
        extp = Path(td) / "extsync" / "memories" / "rule" / "ext-new.md"
        extp.write_text("---\nname: ext-new\ndescription: 外部新增\ntype: rule\nstatus: verified\n"
                        "importance: 5\npinned: true\n---\n外部写入的正文", encoding="utf-8")
        time.sleep(0.02)
        st9.search("ext-new", touch=False)
        inj9 = (Path(td) / "extsync" / "INJECT.md").read_text(encoding="utf-8")
        md9 = (Path(td) / "extsync" / "MEMORY.md").read_text(encoding="utf-8")
        check("ext-new" in inj9 and "ext-new" in md9, "外部新增文件后读入口自愈（INJECT+MEMORY 同步）")
        (Path(td) / "extsync" / "memories" / "rule" / "keep-one.md").unlink()
        st9.search("anything", touch=False)
        inj9b = (Path(td) / "extsync" / "INJECT.md").read_text(encoding="utf-8")
        md9b = (Path(td) / "extsync" / "MEMORY.md").read_text(encoding="utf-8")
        check("keep-one" not in inj9b and "keep-one" not in md9b,
              "外部删除文件后读入口自愈（文件消失靠计数对账暴露）")
        # 19b. 故障注入：关掉 _refresh_static → 外部新增后 INJECT.md 不再跟上，19 必须 FAIL
        st9c = Store(Path(td) / "extsync-off")
        st9c.save(Memory(name="g-first", description="首条", body="A", type="rule",
                         importance=5, status="verified", pinned=True))
        (Path(td) / "extsync-off" / "INJECT.md").write_text(st9c.brief_static(), encoding="utf-8")
        _orig_refresh2 = Store._refresh_static
        Store._refresh_static = lambda self: None
        try:
            extp2 = Path(td) / "extsync-off" / "memories" / "rule" / "g-second.md"
            extp2.write_text("---\nname: g-second\ndescription: 二\ntype: rule\nstatus: verified\n"
                             "importance: 5\npinned: true\n---\nB", encoding="utf-8")
            time.sleep(0.02)
            st9c.search("g-second", touch=False)
            stale9 = "g-second" not in (Path(td) / "extsync-off" / "INJECT.md").read_text(encoding="utf-8")
        finally:
            Store._refresh_static = _orig_refresh2
        check(stale9, "故障注入对照：关掉静态刷新后外部新增不再跟上（证明 19 有效）")

        # 20. 删除：入 .trash、派生视图同步、幂等
        st10 = Store(Path(td) / "del")
        (Path(td) / "del" / "INJECT.md").write_text("placeholder", encoding="utf-8")
        st10.save(Memory(name="doomed", description="待删", body="b", type="rule",
                         importance=5, status="verified", pinned=True))
        check(st10.delete("doomed") is True, "delete 返回 True")
        inj10 = (Path(td) / "del" / "INJECT.md").read_text(encoding="utf-8")
        md10 = (Path(td) / "del" / "MEMORY.md").read_text(encoding="utf-8")
        check(st10.get("doomed") is None and "doomed" not in inj10 and "doomed" not in md10
              and len(list((Path(td) / "del" / ".trash").glob("*doomed.md"))) == 1,
              "删除后：文件入回收站、检索/INJECT/MEMORY 三处同步消失")
        check(st10.delete("doomed") is False and not any("doomed" in p for p in st10.doctor()["problems"]),
              "重复删除幂等返回 False")

        # 21. 坏文件不许静默消失（解析失败进 doctor，好记忆不被拖累）
        st11 = Store(Path(td) / "corrupt")
        st11.save(Memory(name="good-one", description="ok", body="fine"))
        (Path(td) / "corrupt" / "memories" / "fact" / "bad-one.md").write_bytes(b"\xff\xfe\x00 not utf8")
        d11 = st11.doctor()
        check(any("unreadable" in p for p in d11["problems"]) and d11["memories"] == 1,
              "坏文件在 doctor 中可见且不影响好记忆")

        # 22. 索引库损坏自动重建（派生缓存坏了就扔，不让用户面对读不了的库）
        st12 = Store(Path(td) / "dbcorrupt")
        st12.save(Memory(name="survive", description="库坏也要能搜到", body="损坏恢复验证", type="fact"))
        st12.db_path.write_bytes(b"this is not a sqlite database at all")
        hits22 = st12.search("损坏恢复", k=2, touch=False)
        check(any(h["name"] == "survive" for h in hits22), "索引库损坏后自动重建并可检索")

        if fails:
            print("SELFTEST FAILED:")
            for f in fails:
                print("  -", f)
            return 1
        print(f"SELFTEST PASSED ({total[0]}/{total[0]})")
        return 0


# ---------------------------------------------------------------- CLI

def load_config(root: Path) -> dict[str, Any]:
    p = root / "memkit.json"
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="memkit", description="跨 harness 记忆内核（纯本地 / LLM 增强双档）")
    ap.add_argument("--root", default=os.environ.get("MEMKIT_ROOT", str(Path.home() / ".memkit")),
                    help="记忆库根目录（默认 $MEMKIT_ROOT 或 ~/.memkit）")
    ap.add_argument("--mode", choices=["local", "llm"], help="覆盖配置中的运行档")
    ap.add_argument("--json", action="store_true", help="机器可读输出")
    sub = ap.add_subparsers(dest="cmd", required=True)
    _parent = argparse.ArgumentParser(add_help=False)
    _parent.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                         help="机器可读输出（子命令内同样可用）")

    p = sub.add_parser("add", help="写入一条记忆", parents=[_parent])
    p.add_argument("--name", required=True)
    p.add_argument("--description", required=True)
    p.add_argument("--body", default="")
    p.add_argument("--type", default="fact", choices=list(MEM_TYPES))
    p.add_argument("--scope", default="general")
    p.add_argument("--importance", type=int, default=3)
    p.add_argument("--tags", default="")
    p.add_argument("--pinned", action="store_true")
    p.add_argument("--verified", action="store_true")

    p = sub.add_parser("ingest", parents=[_parent], help="批量导入候选（LLM 增强档入口，读 stdin 或文件）")
    p.add_argument("--file", help="JSON 文件；省略则读 stdin")
    p.add_argument("--auto-verify", action="store_true")

    p = sub.add_parser("search", parents=[_parent], help="检索")
    p.add_argument("query")
    p.add_argument("-k", type=int, default=5)
    p.add_argument("--type")
    p.add_argument("--scope")

    p = sub.add_parser("read", parents=[_parent], help="读取一条")
    p.add_argument("name")

    p = sub.add_parser("list", parents=[_parent], help="列出")
    p.add_argument("--type")
    p.add_argument("--scope")
    p.add_argument("--status")

    p = sub.add_parser("adopt", parents=[_parent], help="标记采用（强化）")
    p.add_argument("names", nargs="+")

    p = sub.add_parser("delete", parents=[_parent], help="删除记忆（移入 .trash/，派生视图自动刷新）")
    p.add_argument("names", nargs="+")

    p = sub.add_parser("brief", parents=[_parent], help="输出可注入上下文的记忆块")
    p.add_argument("query", nargs="?", default=None)
    p.add_argument("--static", action="store_true",
                   help="文件通道：附读写边界说明，供不支持 MCP 的宿主自动加载")
    p.add_argument("--out", default=None,
                   help="写入该路径（- 表示 stdout）。走本参数而非 shell 重定向，避免 Windows 默认代码页把中文写成乱码")

    sub.add_parser("index", parents=[_parent], help="重建索引并重写 MEMORY.md")
    p = sub.add_parser("export-rules", parents=[_parent], help="导出规则草案")
    p.add_argument("--min-adopt", type=int, default=None)
    sub.add_parser("doctor", parents=[_parent], help="自检")
    sub.add_parser("stats", parents=[_parent], help="统计")
    sub.add_parser("selftest", parents=[_parent], help="运行内置自检")
    sub.add_parser("mcp", parents=[_parent], help="以 MCP stdio server 运行")

    args = ap.parse_args(argv)

    if args.cmd == "selftest":
        return selftest()

    root = Path(args.root)
    cfg = load_config(root)
    if args.mode:
        cfg["mode"] = args.mode
    store = Store(root, cfg)
    # 读入口先自愈派生视图（外部手改/删文件后无需手动 refresh）。
    # doctor/stats 例外：它们要如实报告过期，不能先把现场治好。
    if args.cmd not in ("doctor", "stats"):
        store.ensure_fresh()

    if args.cmd == "add":
        rep = ingest(store, [{
            "name": args.name, "description": args.description, "body": args.body,
            "type": args.type, "scope": args.scope, "importance": args.importance,
            "tags": [t.strip() for t in args.tags.split(",") if t.strip()],
            "pinned": args.pinned, "status": "verified" if args.verified else "candidate",
        }], auto_verify=args.verified)
        _emit(rep, args.json)
        return 0

    if args.cmd == "ingest":
        raw = Path(args.file).read_text(encoding="utf-8") if args.file else sys.stdin.read()
        data = json.loads(raw)
        if isinstance(data, dict):
            data = [data]
        rep = ingest(store, data, auto_verify=args.auto_verify)
        _emit(rep, args.json)
        return 0

    if args.cmd == "search":
        hits = store.search(args.query, k=args.k, type_=args.type, scope=args.scope)
        if args.json:
            print(json.dumps(hits, ensure_ascii=False, indent=2))
        else:
            for h in hits:
                print(f"{h['score']:.3f}\t{h['type']}/{h['status']}\t{h['name']}\t{h['description']}")
        return 0

    if args.cmd == "read":
        m = store.get(args.name)
        if not m:
            print(f"not found: {args.name}", file=sys.stderr)
            return 2
        print(m.to_markdown())
        return 0

    if args.cmd == "list":
        items = [{"name": m.name, "type": m.type, "scope": m.scope, "status": m.status,
                  "importance": m.importance, "adopted": m.adopted, "description": m.description}
                 for m in store.all_memories()
                 if (not args.type or m.type == args.type)
                 and (not args.scope or m.scope == args.scope)
                 and (not args.status or m.status == args.status)]
        if args.json:
            print(json.dumps(items, ensure_ascii=False, indent=2))
        else:
            for it in items:
                print(f"{it['type']}/{it['status']}\t{it['name']}\t★{it['importance']}\t采用{it['adopted']}\t{it['description']}")
        return 0

    if args.cmd == "adopt":
        print(json.dumps({"adopted": store.adopt(args.names)}, ensure_ascii=False))
        return 0

    if args.cmd == "delete":
        print(json.dumps({"deleted": sum(1 for n in args.names if store.delete(n))}, ensure_ascii=False))
        return 0

    if args.cmd == "brief":
        if args.static:
            entry = str(Path(sys.argv[0]).name) or "memkit.py"
            text = store.brief_static(args.query, entry=entry)
        else:
            text = store.brief(args.query)
        if args.out:
            if args.out == "-":
                print(text)
            else:
                # 显式 UTF-8 + LF：走参数而非 shell 重定向，避免 Windows 默认代码页写坏中文
                op = Path(args.out).expanduser()
                op.parent.mkdir(parents=True, exist_ok=True)
                atomic_write(op, text)
                print(json.dumps({"written": str(op), "bytes": len(text.encode("utf-8"))},
                                 ensure_ascii=False))
        else:
            print(text)
        return 0

    if args.cmd == "index":
        n = store.rebuild_index()
        p = store.write_memory_md()
        print(json.dumps({"indexed": n, "memory_md": str(p)}, ensure_ascii=False))
        return 0

    if args.cmd == "export-rules":
        print(json.dumps(store.export_rules(args.min_adopt), ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "doctor":
        print(json.dumps(store.doctor(), ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "stats":
        d = store.doctor()
        print(json.dumps({k: d[k] for k in ("memories", "by_type", "by_status", "index_rows", "db_bytes", "ok")},
                         ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "mcp":
        mcp_serve(store)
        return 0

    return 1


def _emit(obj: Any, as_json: bool) -> None:
    if as_json:
        print(json.dumps(obj, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(obj, ensure_ascii=False))


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass
    sys.exit(main())

"""基于 SQLite 的轻量分层记忆库（零额外模型内存开销，原生支持中文检索）。"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import re
import sqlite3
import threading
from typing import Iterator, Optional


@dataclass(frozen=True)
class ScreenObservation:
    id: int
    created_at: str
    process_name: str
    window_title: str
    summary: str
    keywords: str
    comment: str


@dataclass(frozen=True)
class ChatRecord:
    id: int
    created_at: str
    role: str
    content: str
    used_vision: bool


@dataclass(frozen=True)
class PetFact:
    key: str
    value: str
    updated_at: str


@dataclass(frozen=True)
class AppProfile:
    process_name: str
    display_name: str
    category: str
    description: str
    source: str  # user | vision
    updated_at: str


def _extract_tokens(text: str) -> set[str]:
    """抽取英文单词 + 中文 2-gram，用于低开销高命中的中文模糊相关性打分。"""
    if not text:
        return set()
    lower = text.lower()
    tokens: set[str] = set(re.findall(r"[a-z0-9_]{2,}", lower))
    cjk_chunks = re.findall(r"[\u4e00-\u9fff]+", lower)
    for chunk in cjk_chunks:
        if len(chunk) == 1:
            tokens.add(chunk)
        else:
            for i in range(len(chunk) - 1):
                tokens.add(chunk[i : i + 2])
    return tokens


def _now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class MemoryStore:
    """线程安全的 SQLite 记忆库：保存屏幕观察情景记忆、聊天记录与长期偏好事实。"""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_db()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS screen_observations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    process_name TEXT NOT NULL,
                    window_title TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    keywords TEXT NOT NULL DEFAULT '',
                    comment TEXT NOT NULL DEFAULT '',
                    dhash TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS chat_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    used_vision INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS pet_facts (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS app_profiles (
                    process_name TEXT PRIMARY KEY,
                    display_name TEXT NOT NULL,
                    category TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    source TEXT NOT NULL DEFAULT 'vision',
                    updated_at TEXT NOT NULL
                );
                """
            )

    def add_observation(
        self,
        process_name: str,
        window_title: str,
        summary: str,
        keywords: str = "",
        comment: str = "",
        dhash: int = 0,
    ) -> int:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO screen_observations
                    (created_at, process_name, window_title, summary, keywords, comment, dhash)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    _now_str(),
                    process_name,
                    window_title,
                    summary,
                    keywords,
                    comment,
                    f"{dhash:016x}",
                ),
            )
            return int(cur.lastrowid)

    def get_recent_observations(self, limit: int = 12) -> list[ScreenObservation]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, created_at, process_name, window_title, summary, keywords, comment
                FROM screen_observations
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [
            ScreenObservation(
                id=row["id"],
                created_at=row["created_at"],
                process_name=row["process_name"],
                window_title=row["window_title"],
                summary=row["summary"],
                keywords=row["keywords"],
                comment=row["comment"],
            )
            for row in rows
        ]

    def delete_observation(self, obs_id: int) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM screen_observations WHERE id = ?", (obs_id,))

    def clear_observations(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM screen_observations")

    def add_chat_message(
        self, role: str, content: str, used_vision: bool = False
    ) -> int:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO chat_messages (created_at, role, content, used_vision)
                VALUES (?, ?, ?, ?)
                """,
                (_now_str(), role, content, 1 if used_vision else 0),
            )
            return int(cur.lastrowid)

    def get_recent_chat(self, limit: int = 12) -> list[ChatRecord]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, created_at, role, content, used_vision
                FROM chat_messages
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        records = [
            ChatRecord(
                id=row["id"],
                created_at=row["created_at"],
                role=row["role"],
                content=row["content"],
                used_vision=bool(row["used_vision"]),
            )
            for row in reversed(rows)
        ]
        return records

    def upsert_fact(self, key: str, value: str) -> None:
        key = key.strip()[:40]
        value = value.strip()[:200]
        if not key or not value:
            return
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO pet_facts (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                (key, value, _now_str()),
            )

    def get_all_facts(self) -> list[PetFact]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT key, value, updated_at FROM pet_facts ORDER BY updated_at DESC"
            ).fetchall()
        return [
            PetFact(key=r["key"], value=r["value"], updated_at=r["updated_at"])
            for r in rows
        ]

    def delete_fact(self, key: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM pet_facts WHERE key = ?", (key,))

    # --- 软件认识本 (app_profiles) ---
    def get_app_profile(self, process_name: str) -> Optional[AppProfile]:
        key = process_name.strip().lower()
        if not key:
            return None
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT process_name, display_name, category, description, source, updated_at
                FROM app_profiles
                WHERE process_name = ?
                """,
                (key,),
            ).fetchone()
        if not row:
            return None
        return AppProfile(
            process_name=row["process_name"],
            display_name=row["display_name"],
            category=row["category"],
            description=row["description"],
            source=row["source"],
            updated_at=row["updated_at"],
        )

    def upsert_app_profile(
        self,
        process_name: str,
        display_name: str,
        category: str,
        description: str = "",
        source: str = "vision",
    ) -> bool:
        """保存软件身份。若已有用户手动教导(source='user')，视觉推断不会覆盖它。"""
        key = process_name.strip().lower()
        cat = category.strip()[:20]
        disp = display_name.strip()[:40] or key
        desc = description.strip()[:80]
        if not key or not cat:
            return False
        with self._lock, self._connect() as conn:
            existing = conn.execute(
                "SELECT source FROM app_profiles WHERE process_name = ?",
                (key,),
            ).fetchone()
            if existing and existing["source"] == "user" and source != "user":
                return False
            conn.execute(
                """
                INSERT INTO app_profiles
                    (process_name, display_name, category, description, source, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(process_name) DO UPDATE SET
                    display_name = excluded.display_name,
                    category = excluded.category,
                    description = excluded.description,
                    source = excluded.source,
                    updated_at = excluded.updated_at
                """,
                (key, disp, cat, desc, source, _now_str()),
            )
            return True

    def get_all_app_profiles(self) -> list[AppProfile]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT process_name, display_name, category, description, source, updated_at
                FROM app_profiles
                ORDER BY updated_at DESC
                """
            ).fetchall()
        return [
            AppProfile(
                process_name=r["process_name"],
                display_name=r["display_name"],
                category=r["category"],
                description=r["description"],
                source=r["source"],
                updated_at=r["updated_at"],
            )
            for r in rows
        ]

    def delete_app_profile(self, process_name: str) -> None:
        key = process_name.strip().lower()
        if not key:
            return
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM app_profiles WHERE process_name = ?", (key,))

    def try_learn_app_correction(
        self,
        user_text: str,
        active_process: str,
        active_display_name: str,
    ) -> Optional[AppProfile]:
        """当用户在对话中纠正当前软件用途时（如“这不是游戏，是AI编程工具”），自动写入软件认识本。"""
        proc = (active_process or "").strip().lower()
        if not proc:
            return None
        text = user_text.strip()
        # 匹配典型纠正/教导句式
        patterns = (
            r"(?:它|这|这个软件|这个应用|当前软件|[^，,。！!？?]{1,20})\s*不是[^，,。！!]{1,12}[，,]\s*(?:它|这)?(?:其实)?是(?:一个|一款|用来)?([^。！!？?]{2,28})",
            r"(?:它|这|这个软件|这个应用|当前软件)\s*(?:其实)?是(?:一个|一款|用来)?([^。！!？?]{2,28})(?:软件|工具|应用|游戏|播放器|浏览器|网站|平台|用的)",
            r"(?:告诉你|记住)[，,：:\s]*(?:它|这|这个软件|[^，,。]{1,20})(?:其实)?是(?:一个|一款)?([^。！!？?]{2,28})",
        )
        desc = ""
        for pat in patterns:
            m = re.search(pat, text)
            if m:
                desc = m.group(1).strip(" 的呀哦呢啦嘛~～")
                if len(desc) >= 2:
                    break
        if not desc:
            return None

        # 简单归类标签
        cat = "自定义软件"
        category_rules = (
            (("开发", "编程", "代码", "ide", "编辑器", "ai", "智能体"), "开发/AI工具"),
            (("游戏", "游玩", "网游", "单机"), "游戏"),
            (("视频", "番剧", "电影", "直播", "播放"), "视频播放"),
            (("音乐", "听歌", "音频"), "音乐播放"),
            (("聊天", "社交", "通讯"), "聊天社交"),
            (("办公", "文档", "表格", "笔记", "学习", "阅读"), "办公学习"),
            (("画画", "剪辑", "设计", "修图", "建模"), "创作工具"),
            (("浏览器", "网页"), "浏览器"),
        )
        desc_l = desc.lower()
        for kws, label in category_rules:
            if any(k in desc_l for k in kws):
                cat = label
                break

        self.upsert_app_profile(
            process_name=proc,
            display_name=active_display_name or proc,
            category=cat,
            description=desc,
            source="user",
        )
        return self.get_app_profile(proc)

    def build_memory_context(
        self,
        query: str,
        current_process: str = "",
        recent_k: int = 3,
        relevant_k: int = 4,
    ) -> str:
        """组合“长期事实 + 最近观察 + 与当前问题最相关的历史记忆”供提示词使用。"""
        sections: list[str] = []

        facts = self.get_all_facts()[:8]
        if facts:
            fact_lines = [f"- {f.key}：{f.value}" for f in facts]
            sections.append("长期记住的关于主人的信息：\n" + "\n".join(fact_lines))

        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, created_at, process_name, window_title, summary, keywords, comment
                FROM screen_observations
                ORDER BY id DESC
                LIMIT 300
                """
            ).fetchall()

        if not rows:
            return "\n\n".join(sections)

        recent = rows[:recent_k]
        recent_ids = {r["id"] for r in recent}

        query_tokens = _extract_tokens(query)
        scored: list[tuple[float, sqlite3.Row]] = []
        for idx, row in enumerate(rows):
            if row["id"] in recent_ids:
                continue
            doc_text = f"{row['process_name']} {row['window_title']} {row['summary']} {row['keywords']}"
            doc_tokens = _extract_tokens(doc_text)
            overlap = len(query_tokens & doc_tokens) if query_tokens else 0
            same_app_bonus = (
                0.8
                if current_process
                and row["process_name"].lower() == current_process.lower()
                else 0.0
            )
            recency_bonus = max(0.0, 0.5 - idx * 0.003)
            score = overlap * 2.0 + same_app_bonus + recency_bonus
            if overlap > 0 or same_app_bonus > 0:
                scored.append((score, row))

        scored.sort(key=lambda item: item[0], reverse=True)
        relevant = [row for _, row in scored[:relevant_k]]

        def _fmt_row(r: sqlite3.Row) -> str:
            ts = r["created_at"][5:16]  # MM-DD HH:MM
            app = r["process_name"] or "桌面"
            return f"- [{ts}] ({app}) {r['summary']}"

        if recent:
            sections.append(
                "最近看到的屏幕内容：\n" + "\n".join(_fmt_row(r) for r in recent)
            )
        if relevant:
            sections.append(
                "相关的历史记忆：\n" + "\n".join(_fmt_row(r) for r in relevant)
            )
        return "\n\n".join(sections)

    def try_extract_manual_fact(self, user_text: str) -> Optional[tuple[str, str]]:
        """如果用户明确说“记住我...”则直接写入长期记忆事实表。"""
        text = user_text.strip()
        m = re.match(r"^(?:请)?(?:帮我)?记住[：:，,\s]*(.+)$", text)
        if not m:
            return None
        fact_val = m.group(1).strip()
        if len(fact_val) < 2:
            return None
        if fact_val.startswith("我"):
            fact_val = "主人" + fact_val[1:]
        key = f"约定_{datetime.now().strftime('%m%d_%H%M')}"
        self.upsert_fact(key, fact_val)
        return key, fact_val

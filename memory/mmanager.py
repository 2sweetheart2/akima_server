import re
import sqlite3
import uuid
from abc import ABC, abstractmethod
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any, List, Optional, Sequence, Tuple

import pymysql

from config import AkimaConfig
from schemas import CalendarEvent, CalendarEventType, Goal, GoalCreate, GoalStatus, SubTask
from utils.idk import ZN, log

STOPWORDS = {
    "что", "как", "про", "был", "была", "было", "были", "это", "этот",
    "для", "над", "при", "или", "все", "весь", "и", "в", "на", "с", "по",
    "у", "о", "же", "не", "а", "но", "то", "так", "там", "тут", "где",
    "кто", "когда", "если", "есть", "мне", "моя", "мой", "себя", "ещё",
    "еще", "уже", "сам", "она", "они", "мое", "мои",
}

try:
    import pymorphy3

    _morph = pymorphy3.MorphAnalyzer()
    MORPH_BACKEND = "pymorphy3"
except ImportError:
    _morph = None
    MORPH_BACKEND = "suffix-rules"

_SUFFIXES = (
    "иями", "ями", "ами", "ией", "ей", "ой", "ый", "ий", "ая", "яя",
    "ое", "ее", "ые", "ие", "ах", "ях", "ам", "ям", "ов", "ев", "ть",
    "ешь", "ишь", "ет", "ит", "ут", "ют", "ат", "ят", "ла", "ло", "ли",
    "на", "но", "ны", "ся", "сь", "а", "я", "о", "е", "у", "ю", "ь", "ы", "и",
)

DEFAULT_PINGS = (
    (6, 0, "Автопинг 6:00"),
    (12, 0, "Автопинг 12:00"),
    (16, 0, "Автопинг 16:00"),
    (21, 0, "Автопинг 21:00"),
    (23, 59, "Автопинг 23:59"),
)

TABLE = "memories"

COLUMN_ALIASES = {
    "id": "id",
    "category": "category",
    "key": "key",
    "value": "value",
    "importance": "importance",
    "confidence": "confidence",
    "created_at": "created_at",
    "updated_at": "updated_at",
}

ALLOWED_UPDATE_FIELDS = ("value", "key", "category", "importance", "confidence")
TRUNCATE_LEN = 120


def _normalize_word(word: str) -> str:
    w = word.lower().replace("ё", "е")

    if _morph is not None:
        try:
            return _morph.parse(w)[0].normal_form
        except Exception:
            pass

    for suf in _SUFFIXES:
        if len(w) > 4 and w.endswith(suf):
            candidate = w[: -len(suf)]
            if len(candidate) >= 4:
                return candidate
    return w


def _tokenize(query: str) -> List[str]:
    """Токенизация запроса: чистые слова, без стоп-слов и мусора."""
    raw = re.findall(r"[a-zа-яё0-9]+", query.lower())
    words = []
    for w in raw:
        if len(w) <= 2 or w in STOPWORDS:
            continue
        words.append(_normalize_word(w))
    return words


def score_memory(row: Sequence, words: List[str]) -> float:
    """
    Считает score для строки памяти.
    Ожидается row: (id, category, key, value, importance, confidence)
    """
    category, key, value = str(row[1]).lower(), str(row[2]).lower(), str(row[3]).lower()
    importance, confidence = float(row[4]), float(row[5])

    key_norm = key.replace("ё", "е")
    cat_norm = category.replace("ё", "е")
    val_norm = value.replace("ё", "е")

    score = 0.0
    for w in words:
        if w in key_norm:
            score += 3.0
        elif w in cat_norm:
            score += 2.0
        elif w in val_norm:
            count = val_norm.count(w)
            score += 1.0 / (1 + max(count - 1, 0) * 0.5)
        else:
            prefix = w[:5]
            if len(prefix) >= 4 and prefix in val_norm:
                score += 0.4

    if score > 0:
        score *= (0.8 + 0.4 * importance) * confidence

    return score


def _record_view(row: dict, full_value: bool = False) -> dict:
    """Форматирует строку БД в публичный вид записи."""
    value = row.get("value") or ""
    view = {
        "id": row.get("id"),
        "category": row.get("category"),
        "key": row.get("key"),
        "importance": row.get("importance"),
        "confidence": row.get("confidence"),
        "created_at": str(row.get("created_at")),
        "updated_at": str(row.get("updated_at")),
    }
    if full_value:
        view["value"] = value
    else:
        view["value_preview"] = value[:TRUNCATE_LEN] + ("..." if len(value) > TRUNCATE_LEN else "")
        view["value_len"] = len(value)
    return view


def rows_to_dict(cursor, rows) -> list[dict]:
    columns = [column[0] for column in cursor.description]
    return [dict(zip(columns, row)) for row in rows]


def row_to_dict(cursor, row) -> dict:
    columns = [column[0] for column in cursor.description]
    return dict(zip(columns, row)) if row else {}


def _parse_dt(value: Any) -> Optional[datetime]:
    """Приводит строку ISO / date / datetime к datetime с учётом ZN."""
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, date):
        dt = datetime.combine(value, time.min)
    elif isinstance(value, str):
        dt = datetime.fromisoformat(value)
    else:
        return None

    if ZN is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=ZN)
    return dt


class _BaseStorage(ABC):
    """Общая логика работы с БД для SQLite и MySQL."""

    placeholder: str = "?"
    quote_char: str = '"'

    def __init__(self):
        self.embending: Any = None

    def _ph(self, sql: str) -> str:
        if self.placeholder == "?":
            return sql
        return sql.replace("?", self.placeholder)

    def _q(self, ident: str) -> str:
        return f"{self.quote_char}{ident}{self.quote_char}"

    @abstractmethod
    def _init_db(self) -> None:
        pass

    @abstractmethod
    def _execute(self, sql: str, params: Sequence[Any] = ()) -> Any:
        pass

    @abstractmethod
    def _executemany(self, sql: str, params_seq: Sequence[Sequence[Any]]) -> Any:
        pass

    @abstractmethod
    def _fetchone(self, sql: str, params: Sequence[Any] = ()) -> Optional[tuple]:
        pass

    @abstractmethod
    def _fetchall(self, sql: str, params: Sequence[Any] = ()) -> list[tuple]:
        pass

    @abstractmethod
    def _fetch_dicts(self, sql: str, params: Sequence[Any] = ()) -> list[dict]:
        pass

    @abstractmethod
    def _fetch_one_dict(self, sql: str, params: Sequence[Any] = ()) -> dict:
        pass

    @abstractmethod
    def _insert_goal_and_subtasks(self, goal_data: dict, subtasks: list, now_str: str) -> int:
        pass

    @abstractmethod
    def _upsert_last_check(self, now_str: str) -> None:
        pass

    @abstractmethod
    def _upsert_memory(
            self,
            category: str,
            key: str,
            value: str,
            importance: float,
            confidence: float,
            now_str: str,
    ) -> dict:
        pass

    def _seed_default_pings(self) -> None:
        row = self._fetchone("SELECT COUNT(*) FROM self_pings")
        if row and row[0] == 0:
            q_hour = self._q("hour")
            q_min = self._q("minute")
            self._executemany(
                self._ph(f"INSERT INTO self_pings ({q_hour}, {q_min}, comment) VALUES (?, ?, ?)"),
                DEFAULT_PINGS,
            )

    def save_cost_snapshot(self, callback, request_id: str) -> str:
        for call in callback.calls:
            self._execute(
                self._ph("""
                    INSERT INTO llm_usage (
                        request_id, generation_id, model, provider,
                        input_tokens, output_tokens, total_tokens,
                        cached_tokens, reasoning_tokens,
                        cost, prompt_cost, completion_cost,
                        duration_ms, cost_source
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """),
                (
                    request_id,
                    call["generation_id"],
                    call["model"],
                    call["provider"],
                    call["input_tokens"],
                    call["output_tokens"],
                    call["total_tokens"],
                    call["cached_tokens"],
                    call["reasoning_tokens"],
                    call["cost"],
                    call["prompt_cost"],
                    call["completion_cost"],
                    call["duration_ms"],
                    call["cost_source"],
                ),
            )
        return request_id

    def get_cost_snapshot(self, limit: int = 100) -> dict:
        limit = max(1, min(int(limit), 1000))
        rows = self._fetch_dicts(
            self._ph("SELECT * FROM llm_usage ORDER BY id DESC LIMIT ?"),
            (limit,),
        )
        totals = self._fetch_one_dict("""
            SELECT
                COUNT(*) AS requests,
                SUM(cost) AS known_cost,
                SUM(CASE WHEN cost IS NULL THEN 1 ELSE 0 END) AS unknown_cost_requests,
                COALESCE(SUM(input_tokens), 0) AS input_tokens,
                COALESCE(SUM(output_tokens), 0) AS output_tokens,
                COALESCE(SUM(reasoning_tokens), 0) AS reasoning_tokens,
                COALESCE(SUM(cached_tokens), 0) AS cached_tokens
            FROM llm_usage
        """)
        return {
            "type": "snapshot",
            "data": rows,
            "totals": totals,
        }

    def memory_inspect(
            self,
            category: Optional[str] = None,
            id_min: Optional[int] = None,
            id_max: Optional[int] = None,
            contains: Optional[str] = None,
            order: str = "DESC",
            limit: int = 20,
            offset: int = 0,
    ) -> dict:
        order_dir = "ASC" if str(order).upper() == "ASC" else "DESC"
        if limit < 0 or offset < 0:
            return {"error": "limit/offset must be >= 0"}
        if limit > 100:
            return {"error": "limit must be less or equals 100"}

        where: list[str] = []
        params: list[Any] = []

        q_cat = self._q(COLUMN_ALIASES["category"])
        q_id = self._q(COLUMN_ALIASES["id"])
        q_val = self._q(COLUMN_ALIASES["value"])

        if category is not None:
            where.append(f"{q_cat} = ?")
            params.append(category)
        if id_min is not None:
            where.append(f"{q_id} >= ?")
            params.append(id_min)
        if id_max is not None:
            where.append(f"{q_id} <= ?")
            params.append(id_max)
        if contains:
            where.append(f"LOWER({q_val}) LIKE ?")
            params.append(f"%{contains.lower()}%")

        where_sql = (" WHERE " + " AND ".join(where)) if where else ""

        count_row = self._fetchone(self._ph(f"SELECT COUNT(*) FROM {TABLE}{where_sql}"), params)
        total_filtered = count_row[0] if count_row else 0

        cat_rows = self._fetchall(
            self._ph(
                f"SELECT {q_cat}, COUNT(*) AS cnt FROM {TABLE}{where_sql} "
                f"GROUP BY {q_cat} ORDER BY cnt DESC"
            ),
            params,
        )
        counters: dict[str, Any] = {
            "total_filtered": total_filtered,
            "by_category": {r[0]: r[1] for r in cat_rows},
        }

        records: list[dict] = []
        if limit > 0:
            sql = self._ph(
                f"SELECT * FROM {TABLE}{where_sql} ORDER BY {q_id} {order_dir} LIMIT ? OFFSET ?"
            )
            rows = self._fetch_dicts(sql, (*params, limit, offset))
            records = [_record_view(r) for r in rows]

        return {"records": records, "counters": counters}

    def memory_search(self, query: str, count: int = 5):
        results = self.embending.search(query, top_k=count) if self.embending is not None else []
        top_score = results[0][1] if results else 0.0
        if top_score >= 0.85:
            return [{"id": r[2], "text": r[0]} for r in results]
        kw_results = self._keyword_fallback(query, count)
        merged = self._merge(results, kw_results, count)
        return [{"id": r[2], "text": r[0]} for r in merged]

    def _keyword_fallback(self, query: str, count: int):
        tokens = query.lower().split()
        scored = []
        for rec in self.get_all_memories():
            text = str(rec[3]).lower()
            hits = sum(1 for t in tokens if t in text)
            if hits > 0:
                scored.append((hits, rec[3], rec[0]))
        scored.sort(key=lambda x: -x[0])
        return [
            (text, min(0.99, hits / max(len(tokens), 1)), rec_id)
            for hits, text, rec_id in scored[:count]
        ]

    def _merge(self, sem, kw, count: int):
        seen, merged = set(), []
        for pair in (sem, kw):
            for item in pair:
                text, score = item[0], item[1]
                rec_id = item[2] if len(item) > 2 else None
                if text in seen:
                    continue
                seen.add(text)
                merged.append((text, score, rec_id))
        return merged[:count]

    def memory_update(
            self,
            id: int,
            value: Optional[str] = None,
            key: Optional[str] = None,
            category: Optional[str] = None,
            importance: Optional[float] = None,
            confidence: Optional[float] = None,
    ) -> dict:
        if id is None:
            return {"error": "id is required"}

        updates: dict[str, Any] = {}
        for field in ALLOWED_UPDATE_FIELDS:
            val = locals().get(field)
            if val is not None:
                updates[field] = float(val) if field in ("importance", "confidence") else str(val)

        if not updates:
            return {"error": "nothing to update"}

        q_id = self._q(COLUMN_ALIASES["id"])
        q_upd = self._q(COLUMN_ALIASES["updated_at"])
        ts = datetime.now(ZN).isoformat()

        exists = self._fetchone(self._ph(f"SELECT COUNT(*) FROM {TABLE} WHERE {q_id} = ?"), (id,))
        if not exists or exists[0] == 0:
            return {"error": f"record with id={id} not found"}

        assignments = [f"{self._q(COLUMN_ALIASES[f])} = ?" for f in updates]
        assignments.append(f"{q_upd} = ?")
        sql = self._ph(f"UPDATE {TABLE} SET {', '.join(assignments)} WHERE {q_id} = ?")
        self._execute(sql, (*updates.values(), ts, id))

        row = self._fetch_one_dict(self._ph(f"SELECT * FROM {TABLE} WHERE {q_id} = ?"), (id,))
        record = _record_view(row, full_value=True)
        if self.embending is not None:
            self.embending.update({"id": record["id"], "text": record["value"]})
        return record

    def remember(
            self,
            category: str,
            key: str,
            value: str,
            importance: float,
            confidence: float,
            now_str: str,
    ) -> dict:
        record = self._upsert_memory(category, key, value, importance, confidence, now_str)
        if self.embending is not None:
            self.embending.add([{"id": record["id"], "text": record["value"]}])
        return record

    def forget(self, id: int) -> None:
        q_id = self._q("id")
        existing = self._fetchone(self._ph(f"SELECT id FROM memories WHERE {q_id} = ?"), (id,))
        if not existing:
            return
        if self.embending is not None:
            self.embending.delete([id])
        self._execute(self._ph(f"DELETE FROM memories WHERE {q_id} = ?"), (id,))

    def get_all_memories(self, order: str = "DESC"):
        order_dir = str(order).upper()
        if order_dir not in ("ASC", "DESC"):
            raise ValueError("order должен быть ASC или DESC")
        q_key = self._q("key")
        return self._fetchall(
            f"SELECT id, category, {q_key}, value, importance, confidence "
            f"FROM memories ORDER BY updated_at {order_dir}"
        )

    def get_by_ids(self, ids: Sequence[Any]):
        if not ids:
            return []
        placeholders = ", ".join(["?"] * len(ids))
        return self._fetchall(
            self._ph(f"SELECT id, value FROM memories WHERE id IN ({placeholders})"),
            tuple(ids),
        )

    def change_status_self_ping(self, id: int, enabled: bool) -> None:
        self._execute(self._ph("UPDATE self_pings SET enabled = ? WHERE id = ?"), (int(enabled), id))

    def get_self_pings(self):
        return self._fetchall("SELECT * FROM self_pings")

    def delete_self_ping(self, id: int) -> bool:
        self._execute(self._ph("DELETE FROM self_pings WHERE id = ?"), (id,))
        return True

    def add_self_ping(self, hour: int, minute: int, comment: str = "None"):
        q_hour = self._q("hour")
        q_min = self._q("minute")
        return self._insert_lastrowid(
            self._ph(f"INSERT INTO self_pings ({q_hour}, {q_min}, comment) VALUES (?, ?, ?)"),
            (hour, minute, comment),
        )

    def delete_subtask_db(self, subtask_id: int) -> None:
        self._execute(self._ph("DELETE FROM subtasks WHERE id = ?"), (subtask_id,))

    def delete_goal_db(self, goal_id: int) -> None:
        self._execute(self._ph("DELETE FROM goals WHERE id = ?"), (goal_id,))

    def save_goal(self, goal_data: dict, subtasks: list, now_str: str) -> int:
        return self._insert_goal_and_subtasks(goal_data, subtasks, now_str)

    def get_single_goal(self, goal_id: int) -> list:
        q_status = self._q("status")
        goal_row = self._fetchone(
            self._ph(f"SELECT id, title, deadline, {q_status}, created_at FROM goals WHERE id = ?"),
            (goal_id,),
        )
        if not goal_row:
            return [None, []]
        subtasks_rows = self._fetchall(
            self._ph("SELECT id, goal_id, title, done, position FROM subtasks WHERE goal_id = ? ORDER BY position"),
            (goal_id,),
        )
        return [goal_row, subtasks_rows]

    def get_all_goals(self) -> list:
        q_status = self._q("status")
        goals_rows = self._fetchall(f"SELECT id, title, deadline, {q_status}, created_at FROM goals")
        subtasks_rows = self._fetchall("SELECT id, goal_id, title, done, position FROM subtasks ORDER BY position")
        return [goals_rows, subtasks_rows]

    def update_subtask_status(self, subtask_id: int, done: bool) -> None:
        self._execute(self._ph("UPDATE subtasks SET done = ? WHERE id = ?"), (int(done), subtask_id))

    def update_goal_status(self, goal_id: int, status: str) -> None:
        q_status = self._q("status")
        self._execute(self._ph(f"UPDATE goals SET {q_status} = ? WHERE id = ?"), (status, goal_id))

    def get_last_check(self, now_str: str) -> str:
        q_key = self._q("key")
        row = self._fetchone(
            self._ph(f"SELECT value FROM system_settings WHERE {q_key} = 'last_check_datetime'")
        )
        return str(row[0]) if row else now_str

    def get_raw_events(self, start_str: str, end_str: str):
        return self._fetchall(
            self._ph("""
                SELECT title, start_datetime, end_datetime, recurrence, description, recurrence_rule
                FROM calendar
                WHERE (start_datetime BETWEEN ? AND ?) OR (recurrence != 'none' AND start_datetime <= ?)
            """),
            (start_str, end_str, end_str),
        )

    def update_last_check(self, now_str: str) -> None:
        self._upsert_last_check(now_str)

    def save_event(self, cl_event: CalendarEvent) -> None:
        self._execute(
            self._ph("""
                INSERT INTO calendar (title, start_datetime, end_datetime, recurrence, description, recurrence_rule)
                VALUES (?, ?, ?, ?, ?, ?)
            """),
            (
                cl_event.title,
                cl_event.start_datetime.isoformat(),
                cl_event.end_datetime.isoformat() if cl_event.end_datetime else None,
                cl_event.recurrence.value,
                cl_event.description,
                cl_event.recurrence_rule,
            ),
        )


class SQLiteStorage(_BaseStorage):
    """Стратегия работы с локальной БД SQLite."""

    placeholder = "?"
    quote_char = '"'

    def __init__(self, db_path: str):
        super().__init__()
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self):
        conn = sqlite3.connect(self.db_path)
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _init_db(self) -> None:
        with self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    category TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL,
                    importance REAL NOT NULL DEFAULT 0.5, confidence REAL NOT NULL DEFAULT 1.0,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    UNIQUE(category, key)
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS triggers (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL, datetime TEXT NOT NULL, message TEXT NOT NULL, save INTEGER NOT NULL DEFAULT 1
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS calendar (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, start_datetime TEXT NOT NULL, end_datetime TEXT,
                    recurrence TEXT NOT NULL DEFAULT 'none' CHECK(recurrence IN ('none', 'daily', 'weekly', 'yearly')),
                    description TEXT, recurrence_rule TEXT
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS system_settings (
                    key TEXT PRIMARY KEY, value TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS goals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    deadline TEXT,
                    status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active', 'done', 'frozen')),
                    created_at TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS subtasks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    goal_id INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    done INTEGER NOT NULL DEFAULT 0,
                    position INTEGER NOT NULL,
                    FOREIGN KEY (goal_id) REFERENCES goals(id) ON DELETE CASCADE
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS self_pings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    hour INTEGER NOT NULL,
                    minute INTEGER NOT NULL,
                    comment TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS llm_usage (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    request_id TEXT NOT NULL,
                    generation_id TEXT UNIQUE,
                    model TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    input_tokens INTEGER DEFAULT 0,
                    output_tokens INTEGER DEFAULT 0,
                    total_tokens INTEGER DEFAULT 0,
                    cached_tokens INTEGER DEFAULT 0,
                    reasoning_tokens INTEGER DEFAULT 0,
                    cost REAL DEFAULT NULL,
                    prompt_cost REAL DEFAULT NULL,
                    completion_cost REAL DEFAULT NULL,
                    duration_ms REAL DEFAULT 0,
                    cost_source TEXT DEFAULT 'unknown',
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
            """)
            db.commit()

        self._seed_default_pings()

    def _execute(self, sql: str, params: Sequence[Any] = ()):
        with self._connect() as db:
            cur = db.execute(sql, params)
            db.commit()
            return cur

    def _executemany(self, sql: str, params_seq: Sequence[Sequence[Any]]):
        with self._connect() as db:
            cur = db.executemany(sql, params_seq)
            db.commit()
            return cur

    def _fetchone(self, sql: str, params: Sequence[Any] = ()) -> Optional[tuple]:
        with self._connect() as db:
            return db.execute(sql, params).fetchone()

    def _fetchall(self, sql: str, params: Sequence[Any] = ()) -> list[tuple]:
        with self._connect() as db:
            return db.execute(sql, params).fetchall()

    def _fetch_dicts(self, sql: str, params: Sequence[Any] = ()) -> list[dict]:
        with self._connect() as db:
            cur = db.execute(sql, params)
            return rows_to_dict(cur, cur.fetchall())

    def _fetch_one_dict(self, sql: str, params: Sequence[Any] = ()) -> dict:
        with self._connect() as db:
            cur = db.execute(sql, params)
            return row_to_dict(cur, cur.fetchone())

    def _insert_lastrowid(self, sql: str, params: Sequence[Any] = ()) -> int:
        with self._connect() as db:
            cur = db.execute(sql, params)
            db.commit()
            return int(cur.lastrowid)

    def _insert_goal_and_subtasks(self, goal_data: dict, subtasks: list, now_str: str) -> int:
        with self._connect() as db:
            cur = db.execute(
                "INSERT INTO goals (title, deadline, status, created_at) VALUES (?, ?, ?, ?)",
                (goal_data["title"], goal_data["deadline"], goal_data["status"], now_str),
            )
            goal_id = int(cur.lastrowid)
            for task in subtasks:
                db.execute(
                    "INSERT INTO subtasks (goal_id, title, done, position) VALUES (?, ?, ?, ?)",
                    (goal_id, task["title"], int(task["done"]), task["position"]),
                )
            db.commit()
            return goal_id

    def _upsert_last_check(self, now_str: str) -> None:
        self._execute(
            """
            INSERT INTO system_settings (key, value) VALUES ('last_check_datetime', ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (now_str,),
        )

    def _upsert_memory(
            self,
            category: str,
            key: str,
            value: str,
            importance: float,
            confidence: float,
            now_str: str,
    ) -> dict:
        with self._connect() as db:
            db.execute(
                """
                INSERT INTO memories (category, key, value, importance, confidence, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(category, key) DO UPDATE SET
                    value = excluded.value,
                    importance = excluded.importance,
                    confidence = excluded.confidence,
                    updated_at = excluded.updated_at
                """,
                (category, key, value, importance, confidence, now_str, now_str),
            )
            cur = db.execute(
                """
                SELECT id, category, key, value, importance, confidence, created_at, updated_at
                FROM memories
                WHERE category = ? AND key = ?
                """,
                (category, key),
            )
            row = row_to_dict(cur, cur.fetchone())
            db.commit()
            return _record_view(row, full_value=True)


class MySQLStorage(_BaseStorage):
    """Стратегия работы с удаленной БД MySQL в Docker."""

    placeholder = "%s"
    quote_char = "`"

    def __init__(self, config: AkimaConfig):
        super().__init__()
        self.config = config
        self._init_db()

    def _connect(self):
        db_name = f"akima_checkpointer_{self.config.owner_chat_id}"
        if db_name.endswith("_804110948"):
            db_name = "akima_checkpointer"
        return pymysql.connect(
            host=self.config.db_ip,
            port=self.config.db_port,
            user=self.config.db_user,
            password=self.config.db_psw,
            database=db_name,
            autocommit=True,
        )

    def _init_db(self) -> None:
        with self._connect() as db:
            with db.cursor() as cursor:
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS memories (
                        id INT AUTO_INCREMENT PRIMARY KEY, category VARCHAR(255) NOT NULL, `key` VARCHAR(255) NOT NULL, value TEXT NOT NULL,
                        importance REAL NOT NULL DEFAULT 0.5, confidence REAL NOT NULL DEFAULT 1.0,
                        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE(category, `key`)
                    )
                """)
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS triggers (
                        id INT AUTO_INCREMENT PRIMARY KEY, name VARCHAR(255) NOT NULL, datetime DATETIME NOT NULL, message TEXT NOT NULL, save INT NOT NULL DEFAULT 1
                    )
                """)
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS calendar (
                        id INT AUTO_INCREMENT PRIMARY KEY, title VARCHAR(255) NOT NULL, start_datetime DATETIME NOT NULL, end_datetime DATETIME,
                        recurrence VARCHAR(50) NOT NULL DEFAULT 'none', description TEXT, recurrence_rule VARCHAR(255)
                    )
                """)
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS system_settings (
                        `key` VARCHAR(255) PRIMARY KEY, value TEXT NOT NULL
                    )
                """)
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS goals (
                        id INT AUTO_INCREMENT PRIMARY KEY,
                        title VARCHAR(255) NOT NULL,
                        deadline DATETIME DEFAULT NULL,
                        `status` VARCHAR(50) NOT NULL DEFAULT 'active',
                        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
                    )
                """)
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS subtasks (
                        id INT AUTO_INCREMENT PRIMARY KEY,
                        goal_id INT NOT NULL,
                        title VARCHAR(255) NOT NULL,
                        done TINYINT(1) NOT NULL DEFAULT 0,
                        position INT NOT NULL,
                        FOREIGN KEY (goal_id) REFERENCES goals(id) ON DELETE CASCADE
                    )
                """)
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS self_pings (
                        id INT AUTO_INCREMENT PRIMARY KEY,
                        `hour` INT NOT NULL,
                        `minute` INT NOT NULL,
                        comment VARCHAR(1024) NOT NULL,
                        enabled BOOLEAN NOT NULL DEFAULT TRUE
                    )
                """)
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS llm_usage (
                        id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
                        request_id VARCHAR(64) NOT NULL,
                        generation_id VARCHAR(128) UNIQUE,
                        model VARCHAR(255) NOT NULL,
                        provider VARCHAR(100) NOT NULL,
                        input_tokens BIGINT UNSIGNED DEFAULT 0,
                        output_tokens BIGINT UNSIGNED DEFAULT 0,
                        total_tokens BIGINT UNSIGNED DEFAULT 0,
                        cached_tokens BIGINT UNSIGNED DEFAULT 0,
                        reasoning_tokens BIGINT UNSIGNED DEFAULT 0,
                        cost DECIMAL(20, 12) DEFAULT NULL,
                        prompt_cost DECIMAL(20, 12) DEFAULT NULL,
                        completion_cost DECIMAL(20, 12) DEFAULT NULL,
                        duration_ms DECIMAL(12, 2) DEFAULT 0,
                        cost_source VARCHAR(32) DEFAULT 'unknown',
                        created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                        INDEX idx_usage_request (request_id),
                        INDEX idx_usage_created (created_at),
                        INDEX idx_usage_model (model)
                    )
                """)

        self._seed_default_pings()

    def _execute(self, sql: str, params: Sequence[Any] = ()):
        with self._connect() as db:
            with db.cursor() as cursor:
                cursor.execute(sql, params)
                return cursor

    def _executemany(self, sql: str, params_seq: Sequence[Sequence[Any]]):
        with self._connect() as db:
            with db.cursor() as cursor:
                cursor.executemany(sql, params_seq)
                return cursor

    def _fetchone(self, sql: str, params: Sequence[Any] = ()) -> Optional[tuple]:
        with self._connect() as db:
            with db.cursor() as cursor:
                cursor.execute(sql, params)
                return cursor.fetchone()

    def _fetchall(self, sql: str, params: Sequence[Any] = ()) -> list[tuple]:
        with self._connect() as db:
            with db.cursor() as cursor:
                cursor.execute(sql, params)
                return cursor.fetchall()

    def _fetch_dicts(self, sql: str, params: Sequence[Any] = ()) -> list[dict]:
        with self._connect() as db:
            with db.cursor() as cursor:
                cursor.execute(sql, params)
                return rows_to_dict(cursor, cursor.fetchall())

    def _fetch_one_dict(self, sql: str, params: Sequence[Any] = ()) -> dict:
        with self._connect() as db:
            with db.cursor() as cursor:
                cursor.execute(sql, params)
                return row_to_dict(cursor, cursor.fetchone())

    def _insert_lastrowid(self, sql: str, params: Sequence[Any] = ()) -> int:
        with self._connect() as db:
            with db.cursor() as cursor:
                cursor.execute(sql, params)
                return int(cursor.lastrowid)

    def _insert_goal_and_subtasks(self, goal_data: dict, subtasks: list, now_str: str) -> int:
        with self._connect() as db:
            with db.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO goals (title, deadline, `status`, created_at)
                    VALUES (%s, %s, %s, %s)
                    """,
                    (goal_data["title"], goal_data["deadline"], goal_data["status"], now_str),
                )
                goal_id = int(cursor.lastrowid)
                for task in subtasks:
                    cursor.execute(
                        """
                        INSERT INTO subtasks (goal_id, title, done, position)
                        VALUES (%s, %s, %s, %s)
                        """,
                        (goal_id, task["title"], int(task["done"]), task["position"]),
                    )
                return goal_id

    def _upsert_last_check(self, now_str: str) -> None:
        self._execute(
            """
            INSERT INTO system_settings (`key`, value) VALUES ('last_check_datetime', %s)
            ON DUPLICATE KEY UPDATE value = VALUES(value)
            """,
            (now_str,),
        )

    def _upsert_memory(
            self,
            category: str,
            key: str,
            value: str,
            importance: float,
            confidence: float,
            now_str: str,
    ) -> dict:
        with self._connect() as db:
            with db.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO memories (category, `key`, value, importance, confidence, created_at, updated_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON DUPLICATE KEY UPDATE
                        value = VALUES(value),
                        importance = VALUES(importance),
                        confidence = VALUES(confidence),
                        updated_at = VALUES(updated_at)
                    """,
                    (category, key, value, importance, confidence, now_str, now_str),
                )
                cursor.execute(
                    """
                    SELECT id, category, `key`, value, importance, confidence, created_at, updated_at
                    FROM memories
                    WHERE category = %s AND `key` = %s
                    """,
                    (category, key),
                )
                row = row_to_dict(cursor, cursor.fetchone())
                return _record_view(row, full_value=True)


class MemoryManager:
    """Единая точка входа. Сама управляет выбором хранилища на основе конфигурации."""

    def __init__(self, config: AkimaConfig, db_path: str = "data/akima.db"):
        self.db: _BaseStorage
        if config.local_db:
            log.info("MemoryManager: инициализация локального SQLite")
            self.db = SQLiteStorage(db_path)
        else:
            log.info("MemoryManager: инициализация удаленного MySQL")
            self.db = MySQLStorage(config)

    def get_cost_snapshot(self, limit: int = 100):
        return self.db.get_cost_snapshot(limit)

    def save_cost_snapshot(self, callback, request_id=None):
        request_id = request_id or str(uuid.uuid4())
        return self.db.save_cost_snapshot(callback, request_id)

    def add_embedding(self, embending: Any) -> None:
        self.db.embending = embending

    def get_calendar_events(self, near_in_days: int = 7) -> list[CalendarEvent]:
        """Получает список всех событий (включая их повторения), которые произойдут в ближайшие N дней."""
        now = datetime.now(ZN)
        end_window = now + timedelta(days=near_in_days)

        start_window_str = self.db.get_last_check(now.isoformat())
        start_window_dt = _parse_dt(start_window_str) or now
        end_window_str = end_window.isoformat()
        rows = self.db.get_raw_events(start_window_str, end_window_str)

        current_events: list[CalendarEvent] = []
        for row in rows:
            title, start_str, end_str, rec_value, description, rec_rule = row

            start_dt = _parse_dt(start_str)
            end_dt = _parse_dt(end_str)

            base_event = CalendarEvent(
                title=title,
                start_datetime=start_dt,
                end_datetime=end_dt,
                recurrence=CalendarEventType(rec_value),
                description=description,
                recurrence_rule=rec_rule,
            )

            duration = (
                (base_event.end_datetime - base_event.start_datetime)
                if base_event.end_datetime
                else timedelta(0)
            )

            if base_event.recurrence == CalendarEventType.NONE:
                current_events.append(base_event)
                continue

            check_date = max(start_window_dt.date(), base_event.start_datetime.date())

            while check_date <= end_window.date():
                is_match = False

                if base_event.recurrence == CalendarEventType.DAILY:
                    is_match = True
                elif base_event.recurrence == CalendarEventType.WEEKLY:
                    if base_event.recurrence_rule:
                        allowed_days = {int(d) for d in base_event.recurrence_rule.split(",") if d.strip()}
                        is_match = check_date.weekday() in allowed_days
                    else:
                        is_match = check_date.weekday() == base_event.start_datetime.weekday()
                elif base_event.recurrence == CalendarEventType.YEARLY:
                    is_match = (
                            check_date.month == base_event.start_datetime.month
                            and check_date.day == base_event.start_datetime.day
                    )

                if is_match:
                    event_start = datetime.combine(check_date, base_event.start_datetime.time())
                    if ZN is not None and event_start.tzinfo is None:
                        event_start = event_start.replace(tzinfo=ZN)
                    event_end = event_start + duration if base_event.end_datetime else None

                    if start_window_dt <= event_start <= end_window:
                        copied_event = base_event.model_copy(
                            update={
                                "start_datetime": event_start,
                                "end_datetime": event_end,
                            }
                        )
                        current_events.append(copied_event)

                check_date += timedelta(days=1)

        self.db.update_last_check(now.isoformat())
        current_events.sort(key=lambda x: x.start_datetime)
        return current_events

    def save_calendar_event(self, cl_event: CalendarEvent) -> None:
        self.db.save_event(cl_event)

    def remember(
            self,
            category: str,
            key: str,
            value: str,
            importance: float = 0.5,
            confidence: float = 1.0,
    ) -> dict:
        log.info(f"[LONG MEMORY] Save {key} with val {value}")
        now_str = datetime.now(ZN).isoformat()
        return self.db.remember(category, key, value, importance, confidence, now_str)

    def forget(self, id: int) -> None:
        log.info(f"[LONG MEMORY] Forget {id}")
        self.db.forget(id)

    def get_memory_rows_count(self) -> int:
        rows = self.db.get_all_memories()
        return len(rows)

    def search(self, query: str, limit: int = 5, order: str = "DESC"):
        rows = self.db.get_all_memories(order=order)
        words = _tokenize(query)
        if not words:
            return rows[:limit]

        scored: List[Tuple[float, Sequence]] = []
        for row in rows:
            s = score_memory(row, words)
            if s > 0:
                scored.append((s, row))

        if not scored:
            return rows[:limit]

        scored.sort(key=lambda x: x[0], reverse=True)
        return [row for _, row in scored[:limit]]

    def save_goal(self, goal: GoalCreate) -> int:
        """Принимает модель создания цели, сохраняет её в БД и возвращает сгенерированный id."""
        log.info(f"[MEMORY] Сохранение новой цели: {goal.title}")
        now_str = datetime.now(ZN).isoformat()

        goal_data = {
            "title": goal.title,
            "deadline": goal.deadline.isoformat() if goal.deadline else None,
            "status": goal.status.value,
        }
        subtasks = [task.model_dump() for task in goal.subtasks]

        return self.db.save_goal(goal_data, subtasks, now_str)

    def get_goals(self) -> List[Goal] | dict:
        """Выгружает все цели со всеми подзадачами из БД и собирает их в модели Pydantic."""
        try:
            goals_rows, subtasks_rows = self.db.get_all_goals()

            subtasks_by_goal: dict[int, list[SubTask]] = defaultdict(list)
            for sub_row in subtasks_rows:
                s_id, g_id, s_title, s_done, s_pos = sub_row
                subtasks_by_goal[g_id].append(
                    SubTask(
                        id=s_id,
                        goal_id=g_id,
                        title=s_title,
                        done=bool(s_done),
                        position=s_pos,
                    )
                )

            result_goals = []
            for g_row in goals_rows:
                g_id, g_title, g_deadline, g_status, g_created = g_row
                result_goals.append(
                    Goal(
                        id=g_id,
                        title=g_title,
                        deadline=_parse_dt(g_deadline),
                        status=GoalStatus(g_status),
                        created_at=_parse_dt(g_created),
                        subtasks=subtasks_by_goal[g_id],
                    )
                )

            result_goals.sort(key=lambda x: x.created_at, reverse=True)
            return result_goals
        except Exception as e:
            return {"error": str(e)}

    def toggle_subtask(self, subtask_id: int, done: bool) -> None:
        """Переключает статус выполнения конкретного шага (подзадачи)."""
        log.info(f"[MEMORY] Обновление подзадачи ID {subtask_id}: done={done}")
        self.db.update_subtask_status(subtask_id, done)

    def update_goal_status(self, goal_id: int, status: GoalStatus) -> None:
        """Обновляет статус цели (active / done / frozen)."""
        log.info(f"[MEMORY] Обновление цели ID {goal_id}: status={status.value}")
        self.db.update_goal_status(goal_id, status.value)

    def get_goal_by_id(self, goal_id: int) -> Optional[Goal]:
        """Получает одну цель со всеми её подзадачами по ID."""
        log.info(f"[MEMORY] Запрос цели по ID: {goal_id}")
        goal_row, subtasks_rows = self.db.get_single_goal(goal_id)

        if not goal_row:
            log.info(f"[MEMORY] Цель с ID {goal_id} не найдена")
            return None

        g_id, g_title, g_deadline, g_status, g_created = goal_row

        subtasks = [
            SubTask(
                id=s_id,
                goal_id=g_id,
                title=s_title,
                done=bool(s_done),
                position=s_pos,
            )
            for s_id, _, s_title, s_done, s_pos in subtasks_rows
        ]

        return Goal(
            id=g_id,
            title=g_title,
            deadline=_parse_dt(g_deadline),
            status=GoalStatus(g_status),
            created_at=_parse_dt(g_created),
            subtasks=subtasks,
        )

    def delete_goal(self, goal_id: int) -> None:
        """Полностью удаляет цель и все её подзадачи из базы данных."""
        log.info(f"[MEMORY] Удаление цели ID {goal_id} (включая все подзадачи)")
        self.db.delete_goal_db(goal_id)

    def delete_subtask(self, subtask_id: int) -> None:
        """Удаляет одну конкретную подзадачу (шаг) по её ID."""
        log.info(f"[MEMORY] Удаление подзадачи ID {subtask_id}")
        self.db.delete_subtask_db(subtask_id)

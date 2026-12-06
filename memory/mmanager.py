import re
import sqlite3
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import List, Optional, Tuple, Sequence, Any

import pymysql

from schemas import CalendarEvent, CalendarEventType, GoalStatus, Goal, SubTask, GoalCreate
from utils.idk import log, ZN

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
    MORPH_BACKEND = "pymorphy2"
except ImportError:
    _morph = None
    MORPH_BACKEND = "suffix-rules"

_SUFFIXES = (
    "иями", "ями", "ами", "ией", "ей", "ой", "ый", "ий", "ая", "яя",
    "ое", "ее", "ые", "ие", "ах", "ях", "ам", "ям", "ов", "ев", "ть",
    "ешь", "ишь", "ет", "ит", "ут", "ют", "ат", "ят", "ла", "ло", "ли",
    "на", "но", "ны", "ся", "сь", "а", "я", "о", "е", "у", "ю", "ь", "ы", "и",
)


def _normalize_word(word: str) -> str:
    w = word.lower().replace("ё", "е")

    if _morph is not None:
        try:
            return _morph.parse(w)[0].normal_form
        except Exception:
            pass  # fallback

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


TABLE = "memories"

# Маппинг полей записи на реальные колонки таблицы.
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

TRUNCATE_LEN = 120  # длина усечённого value в листинге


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


def _fetch_all(cur, sql: str, params: tuple) -> list[dict]:
    cur.execute(sql, params)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, row)) for row in cur.fetchall()]


def rows_to_dict(cursor, rows):
    columns = [column[0] for column in cursor.description]
    return [dict(zip(columns, row)) for row in rows]


def row_to_dict(cursor, row):
    columns = [column[0] for column in cursor.description]
    return dict(zip(columns, row)) if row else {}


class SQLiteStorage:
    """Стратегия работы с локальной БД SQLite"""

    def __init__(self, db_path: str):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self):
        return sqlite3.connect(self.db_path)

    def _init_db(self):
        with self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    category TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL,
                    importance REAL NOT NULL DEFAULT 0.5, confidence REAL NOT NULL DEFAULT 1.0,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    UNIQUE(category, key)
                )""")
            db.execute("""
                CREATE TABLE IF NOT EXISTS triggers (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL, datetime TEXT NOT NULL, message TEXT NOT NULL, save INTEGER NOT NULL DEFAULT 1
                )""")
            db.execute("""
                CREATE TABLE IF NOT EXISTS calendar (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, start_datetime TEXT NOT NULL, end_datetime TEXT,
                    recurrence TEXT NOT NULL DEFAULT 'none' CHECK(recurrence IN ('none', 'daily', 'weekly', 'yearly')),
                    description TEXT, recurrence_rule TEXT
                )""")
            db.execute("""
                CREATE TABLE IF NOT EXISTS system_settings (
                    key TEXT PRIMARY KEY, value TEXT NOT NULL
                )""")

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

            db.commit()

    def delete_subtask_db(self, subtask_id: int):
        with self._connect() as db:
            db.execute("DELETE FROM subtasks WHERE id = ?", (subtask_id,))
            db.commit()

    def delete_goal_db(self, goal_id: int):
        with self._connect() as db:
            db.execute("DELETE FROM goals WHERE id = ?", (goal_id,))
            db.commit()

    def save_goal(self, goal_data: dict, subtasks: list, now_str: str) -> int:
        with self._connect() as db:
            cursor = db.execute("""
                INSERT INTO goals (title, deadline, status, created_at)
                VALUES (?, ?, ?, ?)
            """, (goal_data['title'], goal_data['deadline'], goal_data['status'], now_str))
            goal_id = cursor.lastrowid

            for task in subtasks:
                db.execute("""
                    INSERT INTO subtasks (goal_id, title, done, position)
                    VALUES (?, ?, ?, ?)
                """, (goal_id, task['title'], int(task['done']), task['position']))
            db.commit()
            return goal_id

    def get_single_goal(self, goal_id: int) -> list:
        with self._connect() as db:
            goal_row = db.execute("""
                SELECT id, title, deadline, status, created_at 
                FROM goals WHERE id = ?
            """, (goal_id,)).fetchone()

            if not goal_row:
                return [None, []]

            subtasks_rows = db.execute("""
                SELECT id, goal_id, title, done, position 
                FROM subtasks WHERE goal_id = ? ORDER BY position
            """, (goal_id,)).fetchall()

            return [goal_row, subtasks_rows]

    def get_all_goals(self) -> list:
        with self._connect() as db:
            # Вытягиваем цели
            goals_rows = db.execute("SELECT id, title, deadline, status, created_at FROM goals").fetchall()
            # Вытягиваем подзадачи
            subtasks_rows = db.execute(
                "SELECT id, goal_id, title, done, position FROM subtasks ORDER BY position").fetchall()
            return [goals_rows, subtasks_rows]

    def update_subtask_status(self, subtask_id: int, done: bool):
        with self._connect() as db:
            db.execute("""
                UPDATE subtasks 
                SET done = ? 
                WHERE id = ?
            """, (int(done), subtask_id))
            db.commit()

    def update_goal_status(self, goal_id: int, status: str):
        with self._connect() as db:
            db.execute("""
                UPDATE goals 
                SET status = ? 
                WHERE id = ?
            """, (status, goal_id))
            db.commit()

    def get_last_check(self, now_str: str) -> str:
        with self._connect() as db:
            row = db.execute("SELECT value FROM system_settings WHERE key = 'last_check_datetime'").fetchone()
            return row[0] if row else now_str

    def get_raw_events(self, start_str: str, end_str: str):
        with self._connect() as db:
            return db.execute("""
                SELECT title, start_datetime, end_datetime, recurrence, description, recurrence_rule 
                FROM calendar 
                WHERE (start_datetime BETWEEN ? AND ?) OR (recurrence != 'none' AND start_datetime <= ?)
            """, (start_str, end_str, end_str)).fetchall()

    def update_last_check(self, now_str: str):
        with self._connect() as db:
            db.execute("""
                INSERT INTO system_settings (key, value) VALUES ('last_check_datetime', ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value
            """, (now_str,))
            db.commit()

    def save_event(self, cl_event: CalendarEvent):
        with self._connect() as db:
            db.execute("""
                INSERT INTO calendar (title, start_datetime, end_datetime, recurrence, description, recurrence_rule)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (cl_event.title, cl_event.start_datetime.isoformat(),
                  cl_event.end_datetime.isoformat() if cl_event.end_datetime else None,
                  cl_event.recurrence.value, cl_event.description, cl_event.recurrence_rule))
            db.commit()

    def remember(self, category: str, key: str, value: str, importance: float, confidence: float, now_str: str):
        with self._connect() as db:
            db.execute("""
                INSERT INTO memories (category, key, value, importance, confidence, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(category, key) DO UPDATE SET
                    value = excluded.value,
                    importance = excluded.importance,
                    confidence = excluded.confidence,
                    updated_at = excluded.updated_at
            """, (category, key, value, importance, confidence, now_str, now_str))
            db.commit()

    def forget(self, category: str, key: str):
        with self._connect() as db:
            db.execute("DELETE FROM memories WHERE category = ? AND key = ?", (category, key))
            db.commit()

    def get_all_memories(self, order="DESC"):
        with self._connect() as db:
            return db.execute(
                f"SELECT id, category, key, value, importance, confidence FROM memories ORDER BY importance {order}").fetchall()

    def get_all_memories(self, order: str = "DESC"):
        order = order.upper()

        if order not in ("ASC", "DESC"):
            raise ValueError("order должен быть ASC или DESC")

        with self._connect() as db:
            return db.execute(f"""
                SELECT id, category, `key`, value,
                       importance, confidence
                FROM memories
                ORDER BY updated_at {order}
            """).fetchall()


from config import AkimaConfig


class MySQLStorage:
    """Стратегия работы с удаленной БД MySQL в Docker"""

    def __init__(self, config: AkimaConfig):
        self.config = config
        self.embending: 'EmbeddingIndex' = None
        self._init_db()

    def _connect(self):
        id = f"akima_checkpointer_{self.config.owner_chat_id}"
        if id.endswith("_804110948"):  # sry about what
            id = 'akima_checkpointer'
        return pymysql.connect(
            host=self.config.db_ip,
            port=self.config.db_port,
            user=self.config.db_user,
            password=self.config.db_psw,
            database=id,
            autocommit=True
        )

    def _init_db(self):
        with self._connect() as db:
            with db.cursor() as cursor:
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS memories (
                        id INT AUTO_INCREMENT PRIMARY KEY, category VARCHAR(255) NOT NULL, `key` VARCHAR(255) NOT NULL, value TEXT NOT NULL,
                        importance REAL NOT NULL DEFAULT 0.5, confidence REAL NOT NULL DEFAULT 1.0,
                        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP , updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP , UNIQUE(category, `key`)
                    )""")
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS triggers (
                        id INT AUTO_INCREMENT PRIMARY KEY, name VARCHAR(255) NOT NULL, datetime DATETIME NOT NULL, message TEXT NOT NULL, save INT NOT NULL DEFAULT 1
                    )""")
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS calendar (
                        id INT AUTO_INCREMENT PRIMARY KEY, title VARCHAR(255) NOT NULL, start_datetime DATETIME NOT NULL , end_datetime DATETIME,
                        recurrence VARCHAR(50) NOT NULL DEFAULT 'none', description TEXT, recurrence_rule VARCHAR(255)
                    )""")
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS system_settings (
                        `key` VARCHAR(255) PRIMARY KEY, value TEXT NOT NULL
                    )""")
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

                default_pings = [
                    (6, 0, "Автопинг 6:00"),
                    (12, 0, "Автопинг 12:00"),
                    (16, 0, "Автопинг 16:00"),
                    (21, 0, "Автопинг 21:00"),
                    (23, 59, "Автопинг 23:59")
                ]

                cursor.execute("SELECT COUNT(*) as count FROM self_pings")
                row = cursor.fetchone()

                if row and row[0] == 0:
                    cursor.executemany("""
                        INSERT INTO self_pings (`hour`, `minute`, comment) 
                        VALUES (%s, %s, %s)
                    """, default_pings)

    def save_cost_snapshot(self, callback, request_id):
        with self._connect() as db:
            with db.cursor() as cursor:
                for call in callback.calls:
                    cursor.execute("""
                        INSERT INTO llm_usage (
                            request_id,
                            generation_id,
                            model,
                            provider,
                            input_tokens,
                            output_tokens,
                            total_tokens,
                            cached_tokens,
                            reasoning_tokens,
                            cost,
                            prompt_cost,
                            completion_cost,
                            duration_ms,
                            cost_source
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """, (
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
                    ))
            return request_id

    def get_cost_snapshot(self, limit: int = 100):
        limit = max(1, min(int(limit), 1000))

        with self._connect() as db:
            with db.cursor() as cursor:
                cursor.execute("""
                    SELECT *
                    FROM llm_usage
                    ORDER BY id DESC
                    LIMIT %s
                """, (limit,))

                rows = rows_to_dict(cursor, cursor.fetchall())

                cursor.execute("""
                    SELECT
                        COUNT(*) AS requests,
                        SUM(cost) AS known_cost,
                        SUM(CASE WHEN cost IS NULL THEN 1 ELSE 0 END)
                            AS unknown_cost_requests,
                        COALESCE(SUM(input_tokens), 0) AS input_tokens,
                        COALESCE(SUM(output_tokens), 0) AS output_tokens,
                        COALESCE(SUM(reasoning_tokens), 0) AS reasoning_tokens,
                        COALESCE(SUM(cached_tokens), 0) AS cached_tokens
                    FROM llm_usage
                """)

                totals = row_to_dict(cursor, cursor.fetchone())

                return {
                    "type": "snapshot",
                    "data": rows,
                    "totals": totals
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
        """
        Листинг записей памяти с фильтрами и счётчиками.

        :param category: фильтр по категории (точное совпадение)
        :param id_min: нижняя граница id (включительно)
        :param id_max: верхняя граница id (включительно)
        :param contains: case-insensitive подстрока в value
        :param order: 'ASC' или 'DESC' по id
        :param limit: сколько записей вернуть (0 = только счётчики), max 100
        :param offset: смещение для пагинации
        :return: {'records': [...], 'counters': {...}} либо {'error': str}
        """
        order = "ASC" if str(order).upper() == "ASC" else "DESC"
        if limit < 0 or offset < 0:
            return {"error": "limit/offset must be >= 0"}
        if limit > 100:
            return {"error": "limit must be less or equals 100"}
        limit = min(limit, 100)

        with self._connect() as db:
            with db.cursor() as cur:

                # --- WHERE ---
                where: list[str] = []
                params: list[Any] = []

                if category is not None:
                    where.append(f"{COLUMN_ALIASES['category']} = %s")
                    params.append(category)

                if id_min is not None:
                    where.append(f"{COLUMN_ALIASES['id']} >= %s")
                    params.append(id_min)

                if id_max is not None:
                    where.append(f"{COLUMN_ALIASES['id']} <= %s")
                    params.append(id_max)

                if contains:
                    where.append(f"LOWER({COLUMN_ALIASES['value']}) LIKE %s")
                    params.append(f"%{contains.lower()}%")

                where_sql = (" WHERE " + " AND ".join(where)) if where else ""

                # --- счётчики ---
                counters: dict[str, Any] = {}

                cur.execute(f"SELECT COUNT(*) FROM {TABLE}{where_sql}", tuple(params))
                counters["total_filtered"] = cur.fetchone()[0]

                cur.execute(
                    f"SELECT {COLUMN_ALIASES['category']}, COUNT(*) AS cnt "
                    f"FROM {TABLE}{where_sql} "
                    f"GROUP BY {COLUMN_ALIASES['category']} ORDER BY cnt DESC",
                    tuple(params),
                )
                counters["by_category"] = {r[0]: r[1] for r in cur.fetchall()}

                # --- записи ---
                records: list[dict] = []
                if limit > 0:
                    sql = (
                        f"SELECT * FROM {TABLE}{where_sql} "
                        f"ORDER BY {COLUMN_ALIASES['id']} {order} "
                        f"LIMIT %s OFFSET %s"
                    )
                    rows = _fetch_all(cur, sql, (*params, limit, offset))
                    records = [_record_view(r) for r in rows]

                return {"records": records, "counters": counters}

    def memory_search(self, query, count: int = 5):
        """
        Семантический поиск записей в бд с использованием multilanguage-e5-small
        :param query: строка по которой будет поиск
        :param count: количество ответов
        :return [(text,goal_percent)...]
        """
        results = self.embending.search(query, top_k=count)
        top_score = results[0][1] if results else 0.0
        if top_score >= 0.85:
            return [{"id": r[2], "text": r[0]} for r in results]
        kw_results = self._keyword_fallback(query, count)
        result = self._merge(results, kw_results, count)
        return [{"id": r[2], "text": r[0]} for r in result]

    def _keyword_fallback(self, query, count):
        """Тупой поиск по подстроке/токенам. Возвращает тот же формат."""

        tokens = query.lower().split()
        scored = []
        for rec in self.get_all_memories():  # id, text
            text = rec[3].lower()
            hits = sum(1 for t in tokens if t in text)
            if hits > 0:
                scored.append((hits, rec[3]))
            scored.sort(key=lambda x: -x[0])
            return [(t, min(0.99, h / max(len(tokens), 1)))
                    for h, t in scored[:count]]

    def _merge(self, sem, kw, count):
        """Интерливинг: семантика первая, дубли по text убираем."""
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

    # ---------------------------------------------------------------------------
    # memory_update
    # ---------------------------------------------------------------------------

    def memory_update(
            self,
            id: int,
            value: Optional[str] = None,
            key: Optional[str] = None,
            category: Optional[str] = None,
            importance: Optional[float] = None,
            confidence: Optional[float] = None,
    ) -> dict:
        """
        Частичная правка записи по id без удаления и пересоздания.
        Обновляется только переданное; updated_at трогается всегда.

        :param id: id записи (обязательный)
        :return: полная запись после апдейта либо {'error': str}
        """

        if id is None:
            return {"error": "id is required"}

        updates: dict[str, Any] = {}
        for field in ALLOWED_UPDATE_FIELDS:
            local = locals().get(field)
            if local is not None:
                updates[field] = str(local) if field not in ['importance', 'confidence'] else float(local)
        if len(updates) == 0:
            return {"error": "nothing to update"}
        if not updates:
            return {"error": "nothing to update: pass at least one field"}

        with self._connect() as db:
            with db.cursor() as cur:
                # существует ли запись — сразу честная ошибка, не молчаливый null
                cur.execute(f"SELECT COUNT(*) FROM {TABLE} WHERE {COLUMN_ALIASES['id']} = %s", (id,))
                if cur.fetchone()[0] == 0:
                    cur.close()
                    return {"error": f"record with id={id} not found"}

                set_sql = ", ".join(f"`{COLUMN_ALIASES[f]}` = %s" for f in updates)

                sql = (
                    f"UPDATE {TABLE} SET {set_sql}, "
                    f"{COLUMN_ALIASES['updated_at']} = NOW() "
                    f"WHERE {COLUMN_ALIASES['id']} = %s"
                )
                cur.execute(sql, (*updates.values(), id))

                # вернуть запись после апдейта
                cur.execute(f"SELECT * FROM {TABLE} WHERE {COLUMN_ALIASES['id']} = %s", (id,))
                cols = [d[0] for d in cur.description]
                row = dict(zip(cols, cur.fetchone()))

                cur.close()
                r = _record_view(row, full_value=True)
                self.embending.update({"id": r['id'], "text": r['value']})
                return r

    def change_status_self_ping(self, id: int, enabled: bool):
        with self._connect() as db:
            with db.cursor() as cursor:
                cursor.execute('UPDATE self_pings SET enabled=%s where id=%s', (enabled, id,))

    def get_self_pings(self):
        with self._connect() as db:
            with db.cursor() as cursor:
                cursor.execute('SELECT * FROM self_pings')
                return cursor.fetchall()

    def get_by_ids(self, ids):
        with self._connect() as db:
            with db.cursor() as cursor:
                placeholders = ', '.join(['%s'] * len(ids))
                cursor.execute(
                    f'SELECT id, value FROM memories WHERE id IN ({placeholders})',
                    ids
                )
                return cursor.fetchall()

    def delete_self_ping(self, id):
        with self._connect() as db:
            with db.cursor() as cursor:
                cursor.execute('DELETE FROM self_pings where id =%s', (id,))
                return True

    def add_self_ping(self, hour, minute, comment="None"):
        with self._connect() as db:
            with db.cursor() as cursor:
                cursor.execute('INSERT INTO self_pings (`hour`,`minute`,comment) VALUES (%s,%s,%s)',
                               (hour, minute, comment,))
                return cursor.lastrowid

    def delete_subtask_db(self, subtask_id: int):
        with self._connect() as db:
            with db.cursor() as cursor:
                cursor.execute("DELETE FROM subtasks WHERE id = %s", (subtask_id,))

    def delete_goal_db(self, goal_id: int):
        with self._connect() as db:
            with db.cursor() as cursor:
                cursor.execute("DELETE FROM goals WHERE id = %s", (goal_id,))

    def get_single_goal(self, goal_id: int) -> list:
        with self._connect() as db:
            with db.cursor() as cursor:
                cursor.execute("""
                    SELECT id, title, deadline, `status`, created_at 
                    FROM goals WHERE id = %s
                """, (goal_id,))
                goal_row = cursor.fetchone()

                if not goal_row:
                    return [None, []]

                cursor.execute("""
                    SELECT id, goal_id, title, done, position 
                    FROM subtasks WHERE goal_id = %s ORDER BY position
                """, (goal_id,))
                subtasks_rows = cursor.fetchall()

                return [goal_row, subtasks_rows]

    def save_goal(self, goal_data: dict, subtasks: list, now_str: str) -> int:
        with self._connect() as db:
            with db.cursor() as cursor:
                cursor.execute("""
                    INSERT INTO goals (title, deadline, `status`, created_at)
                    VALUES (%s, %s, %s, %s)
                """, (goal_data['title'], goal_data['deadline'], goal_data['status'], now_str))
                goal_id = cursor.lastrowid

                for task in subtasks:
                    cursor.execute("""
                        INSERT INTO subtasks (goal_id, title, done, position)
                        VALUES (%s, %s, %s, %s)
                    """, (goal_id, task['title'], int(task['done']), task['position']))
                return goal_id

    def get_all_goals(self) -> list:
        with self._connect() as db:
            with db.cursor() as cursor:
                cursor.execute("SELECT id, title, deadline, `status`, created_at FROM goals")
                goals_rows = cursor.fetchall()

                cursor.execute("SELECT id, goal_id, title, done, position FROM subtasks ORDER BY position")
                subtasks_rows = cursor.fetchall()
                return [goals_rows, subtasks_rows]

    def update_subtask_status(self, subtask_id: int, done: bool):
        with self._connect() as db:
            with db.cursor() as cursor:
                cursor.execute("""
                    UPDATE subtasks 
                    SET done = %s 
                    WHERE id = %s
                """, (int(done), subtask_id))

    def update_goal_status(self, goal_id: int, status: str):
        with self._connect() as db:
            with db.cursor() as cursor:
                cursor.execute("""
                    UPDATE goals 
                    SET `status` = %s 
                    WHERE id = %s
                """, (status, goal_id))

    def get_last_check(self, now_str: str) -> str:
        with self._connect() as db:
            with db.cursor() as cursor:
                cursor.execute("SELECT value FROM system_settings WHERE `key` = 'last_check_datetime'")
                row = cursor.fetchone()
                return row[0] if row else now_str

    def get_raw_events(self, start_str: str, end_str: str):
        with self._connect() as db:
            with db.cursor() as cursor:
                cursor.execute("""
                    SELECT title, start_datetime, end_datetime, recurrence, description, recurrence_rule 
                    FROM calendar 
                    WHERE (start_datetime BETWEEN %s AND %s) OR (recurrence != 'none' AND start_datetime <= %s)
                """, (start_str, end_str, end_str))
                return cursor.fetchall()

    def update_last_check(self, now_str: str):
        with self._connect() as db:
            with db.cursor() as cursor:
                cursor.execute("""
                    INSERT INTO system_settings (`key`, value) VALUES ('last_check_datetime', %s)
                    ON DUPLICATE KEY UPDATE value = VALUES(value)
                """, (now_str,))

    def save_event(self, cl_event: CalendarEvent):
        with self._connect() as db:
            with db.cursor() as cursor:
                cursor.execute("""
                    INSERT INTO calendar (title, start_datetime, end_datetime, recurrence, description, recurrence_rule)
                    VALUES (%s, %s, %s, %s, %s, %s)
                """, (cl_event.title, cl_event.start_datetime.isoformat(),
                      cl_event.end_datetime.isoformat() if cl_event.end_datetime else None,
                      cl_event.recurrence.value, cl_event.description, cl_event.recurrence_rule))

    def remember(self, category: str, key: str, value: str, importance: float, confidence: float, now_str: str):
        with self._connect() as db:
            with db.cursor() as cursor:
                cursor.execute("""
                    INSERT INTO memories (category, `key`, value, importance, confidence, created_at, updated_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON DUPLICATE KEY UPDATE
                        value = VALUES(value),
                        importance = VALUES(importance),
                        confidence = VALUES(confidence),
                        updated_at = VALUES(updated_at)
                """, (category, key, value, importance, confidence, now_str, now_str))
                cursor.execute("""
                    SELECT id, category, `key`, value, importance, confidence, created_at, updated_at
                    FROM memories
                    WHERE category = %s AND `key` = %s
                """, (category, key))

                # 3. Возвращаем результат (в виде словаря или кортежа, зависит от настройки курсора)
                r = cursor.fetchone()
                self.embending.add([{"id": r[0], "text": r[3]}])
                cols = [d[0] for d in cursor.description]
                row = dict(zip(cols, r))
                return _record_view(row, True)

    def forget(self, id: int):
        with self._connect() as db:
            with db.cursor() as cursor:
                cursor.execute("SELECT id FROM memories WHERE `id` = %s", (id,))
                result = cursor.fetchone()
                if not result:
                    return
                self.embending.delete([id])
                cursor.execute(f"DELETE FROM memories WHERE `id` = %s", (id,))
                db.commit()

    def get_all_memories(self, order: str = "DESC"):
        order = order.upper()

        if order not in ("ASC", "DESC"):
            raise ValueError("order должен быть ASC или DESC")

        with self._connect() as db:
            with db.cursor() as cursor:
                cursor.execute(f"""
                    SELECT id, category, `key`, value,
                           importance, confidence
                    FROM memories
                    ORDER BY updated_at {order}
                """)
                return cursor.fetchall()


from config import AkimaConfig


class MemoryManager:
    """Единая точка входа. Сама управляет выбором хранилища на основе конфигурации"""

    def __init__(self, config: AkimaConfig, db_path="data/akima.db"):
        if config.local_db:
            log.info("MemoryManager: инициализация локального SQLite")
            self.db = SQLiteStorage(db_path)
        else:
            log.info("MemoryManager: инициализация удаленного MySQL")
            self.db = MySQLStorage(config)

    def get_cost_snapshot(self, limit: int):
        return self.db.get_cost_snapshot(limit)

    def save_cost_snapshot(self, callback, request_id=None):
        request_id = request_id or str(uuid.uuid4())
        self.db.save_cost_snapshot(callback, request_id)

    def add_embedding(self, embending: 'EmbeddingIndex'):
        self.db.embending = embending

    def get_calendar_events(self, near_in_days: int = 7) -> list[CalendarEvent]:
        """Получает список всех событий (включая их повторения), которые произойдут в ближайшие N дней."""
        now = datetime.now(ZN)
        end_window = now + timedelta(days=near_in_days)

        start_window_str = self.db.get_last_check(now.isoformat())
        start_window_dt = datetime.fromisoformat(start_window_str) if isinstance(start_window_str,
                                                                                 str) else start_window_str
        end_window_str = end_window.isoformat()
        rows = self.db.get_raw_events(start_window_str, end_window_str)
        current_events: list[CalendarEvent] = []
        for row in rows:
            # Превращаем кортеж из БД в словарь для Pydantic
            title, start_str, end_str, rec_value, description, rec_rule = row

            # Безопасно инициализируем модель Pydantic (он сам распарсит даты из ISO строк)
            base_event = CalendarEvent(
                title=title,
                start_datetime=datetime.fromisoformat(start_str) if isinstance(start_str, str) else start_str,
                end_datetime=datetime.fromisoformat(end_str) if isinstance(end_str, str) else end_str,
                recurrence=CalendarEventType(rec_value),
                description=description,
                recurrence_rule=rec_rule,
            )

            duration = (
                (base_event.end_datetime - base_event.start_datetime)
                if base_event.end_datetime
                else timedelta(0)
            )

            # Обработка одиночных событий
            if base_event.recurrence == CalendarEventType.NONE:
                current_events.append(base_event)
                continue

            # Обработка повторений (сканируем дни от начала истории до конца окна)
            # Начинаем с даты старта конкретного события, чтобы не генерировать "фантомы" до его создания
            check_date = max(start_window_dt.date(), base_event.start_datetime.date())

            while check_date <= end_window.date():
                is_match = False

                if base_event.recurrence == CalendarEventType.DAILY:
                    is_match = True
                elif base_event.recurrence == CalendarEventType.WEEKLY:
                    if base_event.recurrence_rule:
                        allowed_days = map(
                            int, base_event.recurrence_rule.split(",")
                        )
                        is_match = check_date.weekday() in allowed_days
                    else:
                        is_match = (
                                check_date.weekday() == base_event.start_datetime.weekday()
                        )
                elif base_event.recurrence == CalendarEventType.YEARLY:
                    is_match = (
                            check_date.month == base_event.start_datetime.month
                            and check_date.day == base_event.start_datetime.day
                    )

                if is_match:
                    event_start = datetime.combine(
                        check_date, base_event.start_datetime.time()
                    )
                    event_end = event_start + duration if base_event.end_datetime else None

                    # Проверяем, попадает ли сгенерированная копия в наше скользящее окно
                    if start_window_dt <= event_start <= end_window:
                        # Создаем копию события с актуальными датами
                        copied_event = base_event.model_copy(
                            update={
                                "start_datetime": event_start,
                                "end_datetime": event_end,
                            }
                        )
                        current_events.append(copied_event)

                check_date += timedelta(days=1)

            # 3. Финальный шаг: фиксируем время ТЕКУЩЕГО запуска в БД
        self.db.update_last_check(now.isoformat())
        # Сортируем все найденные события по времени
        current_events.sort(key=lambda x: x.start_datetime)
        return current_events

    def save_calendar_event(self, cl_event: CalendarEvent):
        self.db.save_event(cl_event)

    def remember(self, category: str, key: str, value: str, importance: float = 0.5, confidence: float = 1.0):
        log.info(f"[LONG MEMORY] Save {key} with val {value}")
        now_str = datetime.now(ZN).isoformat()
        self.db.remember(category, key, value, importance, confidence, now_str)

    def forget(self, id: int):
        log.info(f"[LONG MEMORY] Forget {id}")
        self.db.forget(id)

    def get_memory_rows_count(self):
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
            # fallback: ничего не совпало — вернуть самые свежие записи
            return rows[:limit]

        scored.sort(key=lambda x: x[0], reverse=True)
        return [row for _, row in scored[:limit]]

    def save_goal(self, goal: GoalCreate) -> int:
        """Принимает модель создания цели, сохраняет её в БД и возвращает сгенерированный id"""
        log.info(f"[MEMORY] Сохранение новой цели: {goal.title}")
        now_str = datetime.now(ZN).isoformat()

        # Подготавливаем данные цели для базы (дедлайн переводим в строку, если он есть)
        goal_data = {
            "title": goal.title,
            "deadline": goal.deadline.isoformat() if goal.deadline else None,
            "status": goal.status.value
        }

        # Подготавливаем подзадачи
        subtasks = [task.model_dump() for task in goal.subtasks]

        return self.db.save_goal(goal_data, subtasks, now_str)

    def get_goals(self) -> List[Goal]:
        try:
            """Выгружает все цели со всеми подзадачами из БД и собирает их в модели Pydantic"""
            goals_rows, subtasks_rows = self.db.get_all_goals()

            # Группируем подзадачи по их goal_id
            from collections import defaultdict
            subtasks_by_goal = defaultdict(list)

            for sub_row in subtasks_rows:
                s_id, g_id, s_title, s_done, s_pos = sub_row
                subtasks_by_goal[g_id].append(
                    SubTask(
                        id=s_id,
                        goal_id=g_id,
                        title=s_title,
                        done=bool(s_done),
                        position=s_pos
                    )
                )

            # Собираем итоговый список моделей Goal
            result_goals = []
            for g_row in goals_rows:
                g_id, g_title, g_deadline, g_status, g_created = g_row

                result_goals.append(
                    Goal(
                        id=g_id,
                        title=g_title,
                        deadline=datetime.fromisoformat(g_deadline) if isinstance(g_deadline, str) else g_deadline,
                        status=GoalStatus(g_status),
                        created_at=datetime.fromisoformat(g_created) if isinstance(g_created, str) else g_created,
                        subtasks=subtasks_by_goal[g_id]
                    )
                )

            # Сортируем цели: сначала новые
            result_goals.sort(key=lambda x: x.created_at, reverse=True)
            return result_goals
        except Exception as e:
            return {"error": str(e)}

    def toggle_subtask(self, subtask_id: int, done: bool):
        """Переключает статус выполнения конкретного шага (подзадачи)"""
        log.info(f"[MEMORY] Обновление подзадачи ID {subtask_id}: done={done}")
        self.db.update_subtask_status(subtask_id, done)

    def update_goal_status(self, goal_id: int, status: GoalStatus):
        """Обновляет статус цели (active / done / frozen)"""
        log.info(f"[MEMORY] Обновление цели ID {goal_id}: status={status.value}")
        self.db.update_goal_status(goal_id, status.value)

    def get_goal_by_id(self, goal_id: int) -> Optional[Goal]:
        """Получает одну цель со всеми её подзадачами по ID"""
        log.info(f"[MEMORY] Запрос цели по ID: {goal_id}")
        goal_row, subtasks_rows = self.db.get_single_goal(goal_id)

        if not goal_row:
            log.info(f"[MEMORY] Цель с ID {goal_id} не найдена")
            return None

        g_id, g_title, g_deadline, g_status, g_created = goal_row

        # Собираем список подзадач
        subtasks = [
            SubTask(
                id=s_id,
                goal_id=g_id,
                title=s_title,
                done=bool(s_done),
                position=s_pos
            )
            for s_id, _, s_title, s_done, s_pos in subtasks_rows
        ]

        # Возвращаем готовую Pydantic-модель
        return Goal(
            id=g_id,
            title=g_title,
            deadline=datetime.fromisoformat(g_deadline) if isinstance(g_deadline, str) else g_deadline,
            status=GoalStatus(g_status),
            created_at=datetime.fromisoformat(g_created) if isinstance(g_created, str) else g_created,
            subtasks=subtasks
        )

    def delete_goal(self, goal_id: int):
        """Полностью удаляет цель и все её подзадачи из базы данных"""
        log.info(f"[MEMORY] Удаление цели ID {goal_id} (включая все подзадачи)")
        self.db.delete_goal_db(goal_id)

    def delete_subtask(self, subtask_id: int):
        """Удаляет одну конкретную подзадачу (шаг) по её ID"""
        log.info(f"[MEMORY] Удаление подзадачи ID {subtask_id}")
        self.db.delete_subtask_db(subtask_id)

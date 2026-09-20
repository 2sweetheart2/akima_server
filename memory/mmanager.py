import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

import pymysql

from schemas import CalendarEvent, CalendarEventType
from utils.idk import log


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

    def get_all_memories(self):
        with self._connect() as db:
            return db.execute(
                "SELECT id, category, key, value, importance, confidence FROM memories ORDER BY importance DESC").fetchall()


class MySQLStorage:
    """Стратегия работы с удаленной БД MySQL в Docker"""

    def __init__(self, config: dict):
        self.config = config
        self._init_db()

    def _connect(self):
        return pymysql.connect(
            host=self.config['bd_ip'],
            port=3306,
            user=self.config['bd_user'],
            password=self.config['bd_password'],
            database="akima_checkpointer",
            autocommit=True
        )

    def _init_db(self):
        with self._connect() as db:
            with db.cursor() as cursor:
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS memories (
                        id INT AUTO_INCREMENT PRIMARY KEY, category VARCHAR(255) NOT NULL, `key` VARCHAR(255) NOT NULL, value TEXT NOT NULL,
                        importance REAL NOT NULL DEFAULT 0.5, confidence REAL NOT NULL DEFAULT 1.0,
                        created_at VARCHAR(255) NOT NULL, updated_at VARCHAR(255) NOT NULL, UNIQUE(category, `key`)
                    )""")
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS triggers (
                        id INT AUTO_INCREMENT PRIMARY KEY, name VARCHAR(255) NOT NULL, datetime VARCHAR(255) NOT NULL, message TEXT NOT NULL, save INT NOT NULL DEFAULT 1
                    )""")
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS calendar (
                        id INT AUTO_INCREMENT PRIMARY KEY, title VARCHAR(255) NOT NULL, start_datetime VARCHAR(255) NOT NULL, end_datetime VARCHAR(255),
                        recurrence VARCHAR(50) NOT NULL DEFAULT 'none', description TEXT, recurrence_rule VARCHAR(255)
                    )""")
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS system_settings (
                        `key` VARCHAR(255) PRIMARY KEY, value TEXT NOT NULL
                    )""")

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

    def forget(self, category: str, key: str):
        with self._connect() as db:
            with db.cursor() as cursor:
                cursor.execute("DELETE FROM memories WHERE category = %s AND `key` = %s", (category, key))

    def get_all_memories(self):
        with self._connect() as db:
            with db.cursor() as cursor:
                cursor.execute(
                    "SELECT id, category, `key`, value, importance, confidence FROM memories ORDER BY importance DESC")
                return cursor.fetchall()


class MemoryManager:
    """Единая точка входа. Сама управляет выбором хранилища на основе конфигурации"""

    def __init__(self, config: dict, db_path="data/akima.db"):
        if config.get('local_storage', True):
            log.info("MemoryManager: инициализация локального SQLite")
            self.db = SQLiteStorage(db_path)
        else:
            log.info("MemoryManager: инициализация удаленного MySQL")
            self.db = MySQLStorage(config)

    def get_calendar_events(self, near_in_days: int = 7) -> list[CalendarEvent]:
        """Получает список всех событий (включая их повторения), которые произойдут в ближайшие N дней."""
        now = datetime.now()
        end_window = now + timedelta(days=near_in_days)

        start_window_str = self.db.get_last_check(now.isoformat())
        start_window_dt = datetime.fromisoformat(start_window_str)
        end_window_str = end_window.isoformat()
        rows = self.db.get_raw_events(start_window_str, end_window_str)
        current_events: list[CalendarEvent] = []
        for row in rows:
            # Превращаем кортеж из БД в словарь для Pydantic
            title, start_str, end_str, rec_value, description, rec_rule = row

            # Безопасно инициализируем модель Pydantic (он сам распарсит даты из ISO строк)
            base_event = CalendarEvent(
                title=title,
                start_datetime=datetime.fromisoformat(start_str),
                end_datetime=datetime.fromisoformat(end_str) if end_str else None,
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
        now_str = datetime.now().isoformat()
        self.db.remember(category, key, value, importance, confidence, now_str)

    def forget(self, category: str, key: str):
        log.info(f"[LONG MEMORY] Forget {key}")
        self.db.forget(category, key)

    def search(self, query: str, limit: int = 5):
        words = query.lower().split()
        rows = self.db.get_all_memories()

        scored = []
        for row in rows:
            # row[1:4] — это category, key, value
            text = " ".join(str(x).lower() for x in row[1:4])
            score = sum(1 for word in words if word in text)

            if score > 0:
                scored.append((score, row))

        scored.sort(key=lambda x: x[0], reverse=True)
        return [row for score, row in scored[:limit]]

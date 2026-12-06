import asyncio
import io
import mimetypes
import os
import re
import threading
import traceback
from pathlib import Path
from typing import Union

import requests
from pydub import AudioSegment

from memory.mmanager import MemoryManager
from modules.autonomy_module import AkimaAutonomy
from modules.rts.whisper import WhisperAudioProcessor
from utils.idk import log
from utils.paths import TELEGRAM_DOWNLOAD_PATH

API_BASE = "https://api.telegram.org/bot{token}/{method}"
LONG_POLL_TIMEOUT = 25  # сек, держим соединение открытым
CHUNK_SIZE = 1 << 16

# Теги-паузы: заменяются на знаки препинания
PAUSE_TAGS = {
    "break": ", ",
    "long-break": ". ",
}

# Все реальные теги (эмоции, тоны, аудиоэффекты) — просто удаляются
TTS_TAGS = ['happy', 'sad', 'angry', 'excited', 'calm', 'nervous', 'confident', 'surprised', 'satisfied', 'delighted',
            'scared', 'worried', 'upset', 'frustrated', 'depressed', 'empathetic', 'embarrassed', 'disgusted', 'moved',
            'proud', 'relaxed', 'grateful', 'curious', 'sarcastic', 'disdainful', 'unhappy', 'anxious', 'hysterical',
            'indifferent', 'uncertain', 'doubtful', 'confused', 'disappointed', 'regretful', 'guilty', 'ashamed',
            'jealous', 'envious', 'hopeful', 'optimistic', 'pessimistic', 'nostalgic', 'lonely', 'bored',
            'contemptuous', 'sympathetic', 'compassionate', 'determined', 'resigned', 'in a hurry tone', 'shouting',
            'screaming', 'whispering', 'soft tone', 'emphasis', 'laughing', 'chuckling', 'sobbing', 'crying loudly',
            'sighing', 'groaning', 'panting', 'gasping', 'yawning', 'snoring', 'clear throat', 'amused', 'casual',
            'sincerenfr']

# единый паттерн: сортируем по длине, чтобы long-break не конфликтовал с break
_ALL = sorted(set(TTS_TAGS) | set(PAUSE_TAGS), key=len, reverse=True)
_TAG_RE = re.compile(
    r"\[(" + "|".join(re.escape(t) for t in _ALL) + r")\]",
    re.IGNORECASE,
)

_MD_V2_SPECIAL = re.compile(r'([_*\[\]()~`>#+\-=|{}.!\\])')


def escape_markdown_v2(text: str) -> str:
    """
    Экранирует спецсимволы в обычном тексте, оставляя ВСЮ Markdown-разметку
    (включая ссылки, жирный, код) в исходном, чистом виде для Telegram.
    """
    pattern = re.compile(
        r'(```[\s\(\S\)]*?```)'  # 1. Блоки кода
        r'|(`[^`\n]*`)'  # 2. Инлайн код
        r'|(\|\|[\s\S]+?\|\|)'  # 3. Спойлеры
        r'|(\*\*[\s\S]+?\*\*)'  # 4. Жирный (2 звездочки)
        r'|(__[\s\S]+?__)'  # 5. Подчеркнутый
        r'|(~~[\s\S]+?~~)'  # 6. Зачеркнутый
        r'|(\*[^*\n]+\*)'  # 7. Жирный/Курсив (1 звездочка)
        r'|(_[^_\n]+_)'  # 8. Курсив
        r'|(\[[^\]\n]+?\]\([^)\s]+?\))'  # 9. Ссылки целиком: [текст](url)
    )

    parts = []
    last = 0

    for match in pattern.finditer(text):
        plain = text[last:match.start()]
        parts.append(_MD_V2_SPECIAL.sub(r'\\\1', plain))
        parts.append(match.group(0))
        last = match.end()

    remainder = text[last:]
    parts.append(_MD_V2_SPECIAL.sub(r'\\\1', remainder))
    return "".join(parts)


_URL_RE = re.compile(r"https?://\S+|www\.\S+|\S+\.(?: ru|com|org|net|io|su|co)\S*", re.IGNORECASE)
_FILE_OR_DOMAIN_RE = re.compile(r'\b\w+\.[a-zA-Z]{2,4}\b')


def sanitize_tts_tags(text: str) -> str:
    def _repl(m: re.Match) -> str:
        return PAUSE_TAGS.get(m.group(1).lower(), "")

    placeholders = {}

    def _stash(m):
        key = f"\x00STASH{len(placeholders)}\x00"
        placeholders[key] = m.group(0)
        return key

    text = _URL_RE.sub(_stash, text)
    text = _FILE_OR_DOMAIN_RE.sub(_stash, text)

    text = _TAG_RE.sub(_repl, text)
    text = re.sub(r"\s+([,.!?;:])", r"\1", text)  # Удаляем пробелы ПЕРЕД знаками препинания
    text = re.sub(r"([,.!?;:])(?=[^\W\d_])", r"\1 ", text)  # Добавляем пробелы ПОСЛЕ знаков препинания
    text = re.sub(r"^[\s,.!?;:]+", "", text)  # Чистим мусор в начале строки
    text = re.sub(r"[ \t]{2,}", " ", text)  # Схлопываем двойные пробелы

    for key, original_val in placeholders.items():
        text = text.replace(key, original_val)

    return text.strip()


def classify(msg: dict) -> tuple[str | None, str, str | None, int | None]:
    """
    Возвращает (kind, file_id, file_name, file_size) из сообщения,
    либо (None, "", None, None), если файла нет.
    kind: image | document | voice | audio | video
    """
    doc = msg.get("document")
    if doc:
        mime = doc.get("mime_type", "") or ""
        kind = "image" if mime.startswith("image/") else "document"
        return kind, doc["file_id"], doc.get("file_name"), doc.get("file_size")

    for key, kind in (
            ("photo", "image"),
            ("sticker", "image"),
            ("voice", "voice"),
            ("video_note", "voice"),
            ("audio", "audio"),
            ("video", "video"),
            ("animation", "video"),
    ):
        obj = msg.get(key)
        if obj:
            if key == "photo":  # photo — массив размеров, берём крупнейший
                obj = max(obj, key=lambda p: p.get("file_size", 0))
                return kind, obj["file_id"], f"photo_{obj.get('file_unique_id')}.jpg", obj.get("file_size")
            mime = obj.get("mime_type", "") or ""
            if kind == "document_like":
                kind = "image" if mime.startswith("image/") else "document"
            ext = mimetypes.guess_extension(mime) or ".bin"
            name = obj.get("file_name") or f"{key}_{obj.get('file_unique_id')}{ext}"
            return kind, obj["file_id"], name, obj.get("file_size")
    return None, "", None, None


def sanitize_filename(name: str) -> str:
    """Убираем	path-трюки и мусор из имени файла."""
    name = os.path.basename(name or "file")
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)
    return name[:150] or "file"


class TelegramError(Exception):
    def __init__(self, description: str, error_code: int = None, raw_data: dict = None):
        super().__init__(f"Telegram API error ({error_code}): {description}")
        self.description = description
        self.error_code = error_code
        self.raw_data = raw_data


_FLAG_RE = re.compile(r"^MARKDOWN[\s:]*", re.IGNORECASE)

_MD_SURE_RE = re.compile(
    r"```|`[^`]+`"
    r"|\*\*[^*]+\*\*|__[^_]+__"
    r"|~~[^~]+~~|\|\|[^|]+\|\|"
    r"|\[[^\]]+\]\([^)]+\)"
)
_MD_LOOSE = set("`*_~|[")


def has_markdown(text: str) -> bool:
    if _MD_SURE_RE.search(text):
        return True
    return any(c in _MD_LOOSE for c in text)


import re


def is_valid_telegram_markdown(text: str) -> bool:
    """
    Проверяет, сбалансированы ли символы форматирования Telegram Markdown (V1).
    Возвращает True, если текст валиден, и False, если Telegram выдаст ошибку 400.
    """
    # Удаляем экранированные символы (например, \_ или \*), так как они не участвуют в разметке
    text = re.sub(r'\\.', '', text)

    # Стек для отслеживания открытых тегов
    stack = []

    # Для Markdown V1 важны три основных символа: *, _, `
    # Обратите внимание, что мы ищем одиночные символы.
    # Предупреждение: три подряд ломают логику V1, если они не экранированы.
    tokens = re.findall(r'(\*|_|`)', text)

    for token in tokens:
        if stack and stack[-1] == token:
            stack.pop()  # Пара нашлась, закрываем тег
        else:
            stack.append(token)  # Открываем новый тег

    # Если стек пустой — все сущности успешно закрыты
    return len(stack) == 0


def normalize_answer(raw: str) -> tuple[str, bool]:
    """Приводит ответ модели к (текст, нужен_ли_markdown)."""
    text = (raw or "").strip()
    md = False

    while True:
        old_len = len(text)

        # 1) Срезаем TTS-тег, если он в начале
        m_tag = _TAG_RE.match(text)
        if m_tag:
            text = text[m_tag.end():].lstrip()

        # 2) Срезаем флаг MARKDOWN, если он в начале
        m_flag = _FLAG_RE.match(text)
        if m_flag:
            md = True
            text = text[m_flag.end():].lstrip()

        # Если ничего из этого не срезалось на текущей итерации — выходим
        if len(text) == old_len:
            break

    return text, md


def escape_markdown(text: str) -> str:
    # Экранируем символы '_', '*', '[' обратным слэшем
    reserved_characters = ['_', '*', '[']
    for char in reserved_characters:
        text = text.replace(char, f"\\{char}")
    return text


COMMANDS = {
    "/start": "показать список команд",
    "/help": "краткая справка (аналог /start)",
    "/pings_list": "показать все настроенные автопинги",
    "/pings_add": "добавить пинг: /pings_add HH:MM текст",
    "/pings_remove": "удалить пинг: /pings_remove ID",
    "/ping_id": "показать твой chat_id",
}

_COMMAND_RE = re.compile(r"^/(\w+)(?:@\w+)?(?:\s+(.*))?$", re.DOTALL)

# Регистрация команд в меню бота (кнопка "Меню" у поля ввода)
DEFAULT_COMMANDS = [
    {"command": "start", "description": "Список команд"},
    {"command": "pings_list", "description": "Мои автопинги"},
    {"command": "pings_add", "description": "Добавить пинг: HH:MM текст"},
    {"command": "pings_remove", "description": "Удалить пинг по ID"},
    {"command": "ping_id", "description": "Мой chat_id"},
]


def pings_inline_keyboard(rows: list[dict]) -> list[list[dict]]:
    """Inline-кнопки для UI пингов (callback_data вида ping:toggle:<id>)."""
    kb = []
    for r in rows:
        state_emoji = "✅" if r.get("enabled", True) else "🚫"
        kb.append([
            {"text": f"{state_emoji} {r['time']} {r['text'][:20]}", "callback_data": f"ping:toggle:{r['id']}"},
            {"text": "🗑", "callback_data": f"ping:delete:{r['id']}"},
        ])
    kb.append([{"text": "🔁 Обновить", "callback_data": "ping:refresh"}])
    return kb


def _fmt_pings_table(rows: list[dict]) -> str:
    if not rows:
        return "Пингов нет. Добавь: /pings_add HH:MM текст"

    lines = ["Текущие автопинги:"]
    for r in rows:
        ping_id = r[0]
        ping_text = r[3]
        state = "вкл" if r[4] else "выкл"
        hour = r[1]
        minute = r[2]
        ping_time = f"{hour:02d}:{minute:02d}"
        lines.append(f"({ping_id}) {ping_time} — {ping_text} ({state})")

    lines.append("Удалить: /pings_remove ID")
    return "\n".join(lines)


from langchain_core.tools import StructuredTool


class TelegramTool:
    name = "telegram"

    def get_tools(self) -> list[StructuredTool]:
        return [
            StructuredTool.from_function(
                coroutine=self.create_voice_message,
                name='create_voice_message',
                description='Генерирует озвучку текста через FishTTS и кодирует в OGG/Opus для Telegram. Используется для отправки голосовых сообщений'
            ),
            StructuredTool.from_function(
                func=self.send_message,
                name="send_message",
                description="Отправить текстовое сообщение. Возвращает объект Message."
            ),
            StructuredTool.from_function(
                func=self.reply,
                name="reply",
                description="Ответ на конкретное сообщение."
            ),
            StructuredTool.from_function(
                func=self.send_file,
                name="send_file",
                description="Отправляет файл (достаточно указать путь) через телеграм в указанный чат. Отправляет картинки как картинки"
            )
        ]

    def prompt_block(self) -> str:
        return """

                    - Telegram: send_message не использую, если сообщение пришло из Telegram. Один ответ = одно сообщение.
                    Порядок: сначала теги эмоций (сервер сам их срежет), потом текст.
                    Если разметки в ответе нет — флаг не нужен, обычный текст отправляется без него.

                    Парсер: legacy Telegram Markdown (parse_mode="Markdown").
                    Поддерживается: **bold**, __underline__, _italic_, ~~strikethrough~~, ||spoiler||,
                    `inline code`, блоки кода в тройных бэктиках с указанием языка, [Text](URL).
                    Не поддерживается: вложенные стили (**_так_ нельзя** — пиши стили подряд), blockquote.

                    Реальные ограничения legacy-парсера:
                    1. Бэкслэш-экранирование НЕ работает — бэкслэш останется в тексте как обычный символ. Не экранируй ничего.
                    Проблемные фрагменты прячь в backticks: `snake_case`, `**kwargs`, `file_name`.
                    2. Непарные *, _, `, [, ] вызывают ошибку отправки. Не используй [ ] вне ссылок.
                    3. _ внутри слов (snake_case, @user_name) считается началом italic — такие места оборачивай в `code`.
                    4. Символы . ! - + = | { } # ( ) экранировать НЕ нужно — их резервирование касается только MarkdownV2.
                    5. Внутри URL в ссылке нельзя сырые закрывающие скобки и обратный слэш — заменяй на %29 и %5C.
                    6. Если разметка не распарсится, сервер отправит сообщение без parse_mode — ничего не потеряется,
                    но валидность держи сама, а не надейся на страховку.
                    """

    @staticmethod
    def is_enabled(config) -> bool:
        return config.enable_telegram

    def __init__(self, token: str, transcriber=None, whisper: WhisperAudioProcessor = None,
                 max_file_size: int = 50 * 1024 * 1024, db: MemoryManager = None, autonomy: AkimaAutonomy = None):
        self.wishper = whisper
        self._typing_tasks = {}
        self.token = token
        self.offset = 0  # last update_id + 1
        self._stop_event = threading.Event()
        self._async_task = None

        self.download_dir = Path(TELEGRAM_DOWNLOAD_PATH)
        self.download_dir.mkdir(parents=True, exist_ok=True)
        self.transcriber = transcriber
        self.max_file_size = max_file_size
        self._media_groups = {}
        self.tts_module = None
        self.db = db
        self.autonomy = autonomy

    def _call(self, method: str, **params):
        url = API_BASE.format(token=self.token, method=method)
        resp = requests.post(url, json=params, timeout=LONG_POLL_TIMEOUT + 10)
        data = resp.json()
        if not data.get("ok"):
            raise TelegramError(
                description=data.get("description", "Unknown error"),
                error_code=data.get("error_code"),
                raw_data=data
            )
        return data["result"]

    # ---------- Отправка ----------
    def send_message(self, chat_id: int | str, text: str, **kwargs) -> Union[str, dict]:
        """Отправить текстовое сообщение. Возвращает объект Message."""

        text = sanitize_tts_tags(text)
        if isinstance(chat_id, str) and len(chat_id.split('-')) > 1:
            return {"error": 'Chat id of telegram contains only numbers like 8638620007'}
        if len(text) > 4096:
            return {"error": "message len more than 4096"}
        try:
            kwargs["parse_mode"] = "MarkdownV2"
            log.info(f'[TELEGRAM] SendMessage; chat_id={chat_id}, text={escape_markdown_v2(text)}, {kwargs}')

            return self._call("sendMessage", chat_id=chat_id, text=escape_markdown_v2(text), **kwargs)
        except Exception as e:
            if isinstance(e, TelegramError) and "Bad Request: can't parse entities" in str(e):
                try:
                    kwargs.pop('parse_mode', None)
                    log.warning(f"[TELEGRAM] Detected invalid Markdown syntax. {str(e)}")
                    return self._call("sendMessage", chat_id=chat_id, text=text, **kwargs)
                except Exception as e2:
                    log.warning("[TELEGRAM2]")
                    traceback.print_exc()
                    return str(e2)
            log.warning("[TELEGRAM]")
            traceback.print_exc()
            return str(e)

    async def a_send_message(self, chat_id: int | str, text: str, **kwargs) -> Union[str, dict]:
        """Отправить текстовое сообщение. Возвращает объект Message."""
        if isinstance(chat_id, str) and len(chat_id.split('-')) > 1:
            return f'Chat id of telegram contains only numbers like 8638620007'
        try:
            log.info(f'[TELEGRAM ASYNC] SendMessage; chat_id={chat_id}, text={text}, {kwargs}')

            return self._call("sendMessage", chat_id=chat_id, text=text, **kwargs)
        except Exception as e:
            if isinstance(e, TelegramError) and "Bad Request: can't parse entities" in str(e):
                try:
                    kwargs.pop('parse_mode', None)
                    log.warning(f"[TELEGRAM] Detected invalid Markdown syntax. {str(e)}")
                    return self._call("sendMessage", chat_id=chat_id, text=text, **kwargs)
                except Exception as e2:
                    log.warning("[TELEGRAM2]")
                    traceback.print_exc()
                    return str(e2)
            log.warning("[TELEGRAM]")
            traceback.print_exc()
            return str(e)

    def reply(self, chat_id, text: str, reply_to_message_id: int) -> dict:
        """Ответ на конкретное сообщение."""
        return self.send_message(
            chat_id, text, reply_to_message_id=reply_to_message_id, parse_mode="Markdown"
        )

    def send_file(self, chat_id, path: str | Path, caption: str = "") -> dict:
        """Отправить локальный файл пользователю."""
        p = Path(path)
        method = "sendDocument"
        if p.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
            method = "sendPhoto"
        with open(p, "rb") as f:
            resp = requests.post(
                API_BASE.format(token=self.token, method=method),
                data={"chat_id": chat_id, "caption": caption},
                files={"document" if method == "sendDocument" else "photo": (p.name, f)},
                timeout=120,
            )
        data = resp.json()
        if not data.get("ok"):
            raise RuntimeError(f"Telegram API error: {data}")
        return data["result"]

    # ---------- Скачивание ----------
    def get_file_path(self, file_id: str) -> str:
        """Запросить у Telegram file_path для скачивания."""
        return self._call("getFile", file_id=file_id)["file_path"]

    def download_file(self, file_id: str, file_name: str, chat_id) -> dict:
        """
        Скачать файл в download_dir/<chat_id>/<file_name>.
        Возвращает dict: {path, file_name, size}.
        """
        tg_path = self.get_file_path(file_id)
        url = f"https://api.telegram.org/file/bot{self.token}/{tg_path}"
        dest_dir = self.download_dir / str(chat_id)
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / sanitize_filename(file_name)

        with requests.get(url, stream=True, timeout=120) as r:
            r.raise_for_status()
            size = int(r.headers.get("content-length", 0))
            if size > self.max_file_size:
                raise ValueError(f"Файл слишком большой: {size} байт")
            with open(dest, "wb") as f:
                for chunk in r.iter_content(chunk_size=CHUNK_SIZE):
                    f.write(chunk)

        return {"path": str(dest), "file_name": dest.name, "size": dest.stat().st_size, 'url': url}

    def download_file_bytes(self, file_id: str) -> bytes:
        tg_path = self.get_file_path(file_id)

        url = f"https://api.telegram.org/file/bot{self.token}/{tg_path}"

        response = requests.get(
            url,
            timeout=120,
        )

        response.raise_for_status()

        data = response.content

        if not data:
            raise ValueError("Telegram вернул пустой файл")

        if len(data) > self.max_file_size:
            raise ValueError(
                f"Файл слишком большой: {len(data)} байт"
            )

        log.info(
            f"[TELEGRAM] Voice bytes: "
            f"size={len(data)}, "
            f"content_type={response.headers.get('Content-Type')}, "
            f"header={data[:16]!r}"
        )

        return data

    # ---------- Получение (ручной режим) ----------

    def get_updates(self, timeout: int = 0) -> list[dict]:
        params = {"offset": self.offset, "allowed_updates": ["message"]}
        if timeout:
            params["timeout"] = timeout
        return self._call("getUpdates", **params)

    def send_voice(self, chat_id: int | str, voice_bytes: bytes, caption: str = "") -> dict:
        """
        Отправляет готовые байты OGG/Opus как голосовое сообщение в Telegram.
        """
        log.info(f'[TELEGRAM] SendVoice; chat_id={chat_id}, size={len(voice_bytes)} bytes')

        # Передаем байты через io.BytesIO, притворяясь файлом с расширением .ogg
        voice_file = io.BytesIO(voice_bytes)
        voice_file.name = "voice.ogg"

        url = API_BASE.format(token=self.token, method="sendVoice")
        resp = requests.post(
            url,
            data={"chat_id": chat_id, "caption": caption},
            files={"voice": (voice_file.name, voice_file, "audio/ogg")},
            timeout=120,
        )
        data = resp.json()
        if not data.get("ok"):
            raise RuntimeError(f"Telegram API error during sendVoice: {data}")
        return data["result"]

    # ---------- Инструменты ИИ (Tools) ----------

    async def transcribe_telegram_voice(
            self,
            ogg_bytes: bytes,
    ) -> str:

        return await self.wishper.transcribe_telegram_voice(
            ogg_bytes
        )

    # Оборачиваем декоратором @tool, чтобы LangChain понимал её как инструмент
    async def create_voice_message(self, chat_id: str, text: str) -> str:
        """
        Генерирует озвучку текста через FishTTS, конвертирует в OGG/Opus и отправляет голосовое сообщение.
        Используй этот инструмент, если пользователь попросил ответить ему голосом или отправить аудиосообщение.
        """
        log.info(f"[TelegramTool] Запуск генерации голосового для: {text!r}")

        pcm_buffer = io.BytesIO()

        # Сбор чанков из FishTTS в один буфер
        def on_audio_chunk(chunk: bytes):
            if chunk:
                pcm_buffer.write(chunk)

        # Привязываем callback
        self.tts_module.on_audio = on_audio_chunk

        try:
            # Убираем блокировку основного потока при расчетах нейросети FishTTS
            await asyncio.to_thread(self.tts_module.start)
            await asyncio.to_thread(self.tts_module.feed, text)
            await asyncio.to_thread(self.tts_module.flush)
            await asyncio.to_thread(self.tts_module.finish)
            await asyncio.to_thread(self.tts_module.wait)
        except Exception as e:
            log.error(f"[TelegramTool] Ошибка FishTTS: {e}")
            return f"Ошибка FishTTS: {e}"

        pcm_data = pcm_buffer.getvalue()
        if not pcm_data:
            return "Аудиоданные пусты."

        log.info("[TelegramTool] Конвертация PCM в OGG/Opus через pydub...")

        # Временный файл для сохранения голосового сообщения
        temp_voice_path = self.download_dir / f"temp_voice_{chat_id}.ogg"

        # Выносим тяжелую конвертацию аудио и работу ffmpeg в отдельный системный поток
        def convert_and_export():
            audio = AudioSegment.from_raw(
                io.BytesIO(pcm_data),
                sample_width=2,
                frame_rate=self.tts_module.sample_rate,
                channels=1
            )
            audio.export(
                str(temp_voice_path),
                format="ogg",
                codec="libopus",
                bitrate="32k"
            )

        try:
            # Запускаем синхронную конвертацию pydub асинхронно
            await asyncio.to_thread(convert_and_export)
        except Exception as e:
            log.error(f"[TelegramTool] Ошибка конвертации Pydub: {e}")
            if temp_voice_path.exists():
                os.remove(temp_voice_path)
            return f"Ошибка кодирования аудио: {e}"

        # Отправка файла
        try:
            # Чтение файла — операция быстрая, но для порядка можно тоже в поток
            with open(temp_voice_path, "rb") as f:
                ogg_opus_bytes = f.read()

            # Твой оригинальный вызов отправки
            await asyncio.to_thread(self.send_voice, chat_id, ogg_opus_bytes)
            return "Голосовое сообщение успешно отправлено!"

        except Exception as e:
            log.error(f"[TelegramTool] Ошибка отправки: {e}")
            return f"Не удалось отправить голосовое: {e}"

        finally:
            if temp_voice_path.exists():
                os.remove(temp_voice_path)

    @staticmethod
    def _parse_command(text: str) -> tuple[str | None, str]:
        """'/pings_add 07:00 текст' -> ('pings_add', '07:00 текст')"""
        m = _COMMAND_RE.match((text or "").strip())
        if not m:
            return None, ""
        return m.group(1).lower(), (m.group(2) or "").strip()

    async def _handle_command(self, msg: dict) -> bool:
        """
        Вызывается в polling-цикле ДО on_message.
        True = команда съедена, Акиме не передавать.
        """
        text = (msg.get("text") or "").strip()
        if not text.startswith("/"):
            return False

        name, args = self._parse_command(text)
        if not name:
            return False

        chat_id = msg["chat_id"]
        handler = getattr(self, f"_cmd_{name}", None)

        # Неизвестная команда — пропускаем дальше к Акиме (вдруг она захочет ответить)
        if handler is None:
            await self.a_send_message(chat_id, f"Ошибка команды /{name}: такой команды не существует")
            return True

        try:
            await handler(chat_id, args)
        except Exception as e:
            log.error(f"[TELEGRAM] command /{name} error: {e}")
            traceback.print_exc()
            await self.a_send_message(chat_id, f"Ошибка команды /{name}: {e}")
        return True

    async def _cmd_start(self, chat_id, args: str):
        lines = ["Доступные команды:"]
        lines += [f"{cmd} — {desc}" for cmd, desc in COMMANDS.items()]
        await self.a_send_message(chat_id, "\n".join(lines))

    async def _cmd_help(self, chat_id, args: str):
        await self._cmd_start(chat_id, args)

    async def _cmd_ping_id(self, chat_id, args: str):
        await self.a_send_message(chat_id, f"Твой chat_id: {chat_id}")

    async def _cmd_pings_list(self, chat_id, args: str):
        if self.db is None:
            await self.a_send_message(chat_id, "Пинг-модуль ещё не подключён к БД")
            return
        await self.a_send_message(chat_id, _fmt_pings_table(self.db.db.get_self_pings()))

    async def _cmd_pings_add(self, chat_id, args: str):
        parts = args.split(" ", 1)
        print(parts)
        if not re.match(r"^([01]?\d|2[0-3]):([0-5]\d)$", parts[0]):
            await self.a_send_message(chat_id, "Формат: /pings_add HH:MM текст")
            return
        t = parts[0]
        if len(parts) > 1:
            text = parts[1].strip()
        else:
            text = f"Автопинг {t}"
        if self.db is None:
            await self.a_send_message(chat_id, "Пинг-модуль ещё не подключён к БД")
            return
        hour, minute = t.split(":")
        ping_id = self.db.db.add_self_ping(int(hour), int(minute), text)
        active_wakeups = [(row[1], row[2], row[3]) for row in self.db.db.get_self_pings()]
        self.autonomy.disable_daily_wakeups()
        self.autonomy.enable_daily_wakeups(active_wakeups)
        await self.a_send_message(chat_id, f"Пинг добавлен: [{ping_id}] {t} — {text}")

    async def _cmd_pings_remove(self, chat_id, args: str):
        if self.db is None:
            await self.a_send_message(chat_id, "Пинг-модуль ещё не подключён к БД")
            return
        if not args.isdigit():
            await self.a_send_message(chat_id, "Формат: /pings_remove ID (ID из /pings_list)")
            return
        ok = self.db.db.delete_self_ping(int(args))
        active_wakeups = [(row[1], row[2], row[3]) for row in self.db.db.get_self_pings()]
        self.autonomy.disable_daily_wakeups()
        self.autonomy.enable_daily_wakeups(active_wakeups)
        await self.a_send_message(chat_id, f"Пинг {args} удалён" if ok else f"Пинг {args} не найден")

    def set_my_commands(self):
        """Зарегистрировать команды в меню бота. Вызвать один раз при старте."""
        return self._call("setMyCommands", commands=DEFAULT_COMMANDS)

    async def _parse_updates(self, updates) -> list[dict]:
        result = []

        for upd in updates:
            self.offset = upd["update_id"] + 1

            msg = upd.get("message")
            if not msg:
                continue

            item = {
                "chat_id": msg["chat"]["id"],
                "message_id": msg["message_id"],
                "media_group_id": msg.get("media_group_id"),
                "from_name": msg.get("from", {}).get("first_name", ""),
                "username": msg.get("from", {}).get("username"),
                "text": msg.get("text", ""),
                "date": msg.get("date"),
                "file": None,
            }

            if "caption" in msg:
                item["text"] = msg["caption"]

            kind, file_id, name, size = classify(msg)

            if kind:
                try:
                    # =========================
                    # TELEGRAM VOICE
                    # =========================
                    if kind == "voice" and self.wishper:
                        log.info(
                            f"[TELEGRAM] Получено voice: "
                            f"file_id={file_id}, size={size}"
                        )

                        # Только RAM, никакого файла
                        voice_bytes = await asyncio.to_thread(
                            self.download_file_bytes,
                            file_id,
                        )

                        log.info(
                            f"[TELEGRAM] Voice загружен в RAM: "
                            f"{len(voice_bytes)} bytes"
                        )

                        # OGG/Opus -> PCM -> Whisper
                        text = await self.transcribe_telegram_voice(voice_bytes)
                        item["text"] = '[VoiceOverTelegram] ' + text
                        item["file"] = {
                            "kind": "voice",
                            "file_name": name,
                            "size": len(voice_bytes),
                        }
                        log.info(f"[TELEGRAM] Whisper: {text!r}")

                    # =========================
                    # ВСЕ ОСТАЛЬНЫЕ ФАЙЛЫ
                    # =========================
                    else:
                        info = await asyncio.to_thread(
                            self.download_file,
                            file_id,
                            name,
                            item["chat_id"],
                        )

                        mime, _ = mimetypes.guess_type(info["file_name"])
                        info.update({
                            "kind": kind,
                            "mime_type": mime,
                        })
                        item["file"] = info
                except Exception as e:
                    log.exception("[TELEGRAM] Ошибка обработки файла")

                    item["text"] = (
                            item["text"]
                            + f" [ошибка обработки файла: {e}]"
                    ).strip()

            result.append(item)

        return result

    # ---------- Long polling (async) ----------
    async def _polling_loop_async(self, on_message, allowed_ids=None):
        loop = asyncio.get_running_loop()
        while not self._stop_event.is_set():
            try:
                updates = await loop.run_in_executor(
                    None, lambda: self.get_updates(timeout=LONG_POLL_TIMEOUT)
                )
                for msg in await self._parse_updates(updates):
                    if allowed_ids and msg["chat_id"] not in allowed_ids:
                        continue

                    try:
                        # Команды перехватываются тем же ботом, до передачи Акиме
                        if await self._handle_command(msg):
                            continue

                        # Проверяем, принадлежит ли сообщение медиагруппе (альбому)
                        media_group_id = msg.get("media_group_id")

                        if media_group_id:
                            # Обрабатываем пачку картинок
                            await self._handle_media_group(msg, media_group_id, on_message)
                        else:
                            # Обычное одиночное сообщение улетает сразу
                            await on_message(msg)

                    except Exception as e:
                        log.error(f"[telegram_tool_v2] on_message error: {e}")
            except asyncio.CancelledError:
                break
            except Exception as e:
                log.error(f"[telegram_tool_v2] polling error: {e}")
                await asyncio.sleep(3)

    async def _handle_media_group(self, msg: dict, group_id: str, on_message):
        """Накапливает файлы из медиагруппы и отправляет их одним пакетом по таймауту"""
        # Если группы еще нет в кэше — создаем структуру
        if group_id not in self._media_groups:
            self._media_groups[group_id] = {
                "base_msg": msg,  # Сюда запишется первое сообщение (оно обычно с текстом/капшеном)
                "files": [],  # Список всех файлов в альбоме
                "timer_task": None  # Задача-таймер для отправки
            }

        # Сохраняем файл, если он распарсился в _parse_updates
        if msg["file"]:
            self._media_groups[group_id]["files"].append(msg["file"])

        # Если в последующих апдейтах вдруг прилетел текст, а в первом не было — сохраняем
        if msg["text"] and not self._media_groups[group_id]["base_msg"]["text"]:
            self._media_groups[group_id]["base_msg"]["text"] = msg["text"]

        # Сбрасываем/перезапускаем таймер ожидания (0.5 секунд достаточно, так как апдейты летят пачкой)
        if self._media_groups[group_id]["timer_task"]:
            self._media_groups[group_id]["timer_task"].cancel()

        self._media_groups[group_id]["timer_task"] = asyncio.create_task(
            self._wait_and_send_group(group_id, on_message)
        )

    async def _wait_and_send_group(self, group_id: str, on_message):
        try:
            # Ждем полсекунды после ПРИЛЕТА ПОСЛЕДНЕЙ картинки из пачки
            await asyncio.sleep(0.5)

            group = self._media_groups.pop(group_id, None)
            if not group:
                return

            final_msg = group["base_msg"]

            # Модифицируем структуру: теперь в поле "file" лежит не один файл,
            # а массив "files". Твой агент сможет прочитать их циклом.
            final_msg["files"] = group["files"]
            # Для обратной совместимости оставим первый файл в сингл-поле
            final_msg["file"] = group["files"][0] if group["files"] else None

            log.info(f"[telegram_tool_v2] Отправка склеенного альбома из {len(group['files'])} файлов")
            await on_message(final_msg)

        except asyncio.CancelledError:
            pass  # Таймер был перебит новой картинкой, это нормально

    def start_polling_async(self, on_message, allowed_ids=None):
        self._stop_event.clear()
        self._async_task = asyncio.ensure_future(
            self._polling_loop_async(on_message, allowed_ids)
        )
        return self._async_task

    async def stop_polling_async(self):
        self._stop_event.set()
        if self._async_task:
            self._async_task.cancel()
            try:
                await self._async_task
            except asyncio.CancelledError:
                pass
            self._async_task = None

    # ---------- Long polling (thread) ----------
    # def _polling_loop_thread(self, on_message, allowed_ids):
    #     while not self._stop_event.is_set():
    #         try:
    #             updates = self.get_updates(timeout=LONG_POLL_TIMEOUT)
    #             for msg in await self._parse_updates(updates):
    #                 if allowed_ids and msg["chat_id"] not in allowed_ids:
    #                     continue
    #                 try:
    #                     res = on_message(msg)
    #                     if asyncio.iscoroutine(res):
    #                         asyncio.run(res)
    #                 except Exception as e:
    #                     log.error(f"[telegram_tool_v2] on_message error: {e}")
    #         except Exception as e:
    #             log.error(f"[telegram_tool_v2] polling error: {e}")
    #             self._stop_event.wait(3)

    # def start_polling_thread(self, on_message, allowed_ids=None):
    #     self._stop_event.clear()
    #     t = threading.Thread(
    #         target=self._polling_loop_thread,
    #         args=(on_message, allowed_ids),
    #         daemon=True,
    #     )
    #     t.start()
    #     return t

    def stop_polling(self):
        self._stop_event.set()

    # ---------- Служебное ----------
    def get_me(self) -> dict:
        return self._call("getMe")

    def get_chat_id_by_update(self):
        msgs = self.get_new_messages()
        return msgs[-1]["chat_id"] if msgs else None

    def set_typing(self, chat_id):
        """Включить индикатор «печатает» в цикле, пока не вызовут stop_typing."""
        self.stop_typing(chat_id)  # если уже был — гасим старый
        loop = asyncio.get_running_loop()
        task = loop.create_task(self._typing_loop(chat_id))
        self._typing_tasks[chat_id] = task

    async def _typing_loop(self, chat_id):
        try:
            while True:
                await asyncio.to_thread(
                    self._call, "sendChatAction",
                    chat_id=chat_id, action="typing"
                )
                await asyncio.sleep(4)  # статус живёт 5 сек — шлём чуть раньше
        except asyncio.CancelledError:
            pass

    def stop_typing(self, chat_id):
        task = self._typing_tasks.pop(chat_id, None)
        if task:
            task.cancel()

import asyncio
import base64
import datetime
import getpass
import json
import os
import platform
import traceback
import uuid

import aiosqlite
import langchain
from deepagents.backends import StateBackend
from langchain.agents import create_agent
from langchain.agents.middleware import SummarizationMiddleware
from langchain_core.tools import StructuredTool
from langchain_openai import ChatOpenAI
from langchain_openrouter import ChatOpenRouter
from langgraph.checkpoint.mysql.aio import AIOMySQLSaver
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from memory.mmanager import MemoryManager
from modules.internet import InternetSearch
from modules.memory import AkimaMemoryManager
from modules.selftrigger import TimerManager
from modules.simple_tool_manager import get_tools
from modules.telegram_tool import TelegramTool, TelegramError
from schemas import MyContext2, AkimaResponse, LocalTimer, TimerType
from utils.idk import log
from utils.strings import AKIMA_PROMPT
langchain.debug = True

class Akima:

    def __init__(self, api_key, api_url, config={}):
        self.config = {"configurable": {"thread_id": str(uuid.uuid4())}}
        self.checkpointer = None
        self.program_config = config
        self.dev = self.program_config['dev']

        self.api_key = api_key
        self.api_url = api_url

        self.tlss = [self.create_timer]
        self.tlss += get_tools()

        self.internet = InternetSearch(None)
        self.memory = AkimaMemoryManager()

        self.tlss += self.internet.get_tools
        self.tlss += self.memory.get_tools

        akima_db_folder = "data\\"
        os.makedirs(akima_db_folder, exist_ok=True)
        self._vision_in_progress: set[str] = set()
        self._vision_tasks: set[asyncio.Task] = set()
        self.db_file_path = os.path.join(akima_db_folder, "agent_memory.db")
        self.timer_manager = TimerManager(self.telegram_callback, self.msg_box_callback)

        self.tg_bot_token = os.getenv("TELEGRAM_BOT_TOKEN", None)
        if self.tg_bot_token is None:
            self.telegram = None
            self.telegram_owner_id = None
            log.warn('telegram disabled')
        else:
            self.telegram_owner_id = int(os.getenv('TELEGRAM_OWNER_ID'))
            self.telegram = TelegramTool(self.tg_bot_token)

            self.tlss += [
                StructuredTool.from_function(
                    func=self.telegram.get_new_messages,
                    name="get_new_messages",
                    description="Получить новые сообщения."
                ),
                StructuredTool.from_function(
                    func=self.telegram.send_message,
                    name="send_message",
                    description="Отправить текстовое сообщение. Возвращает объект Message."
                ),
                StructuredTool.from_function(
                    func=self.telegram.reply,
                    name="reply",
                    description="Ответ на конкретное сообщение."
                )
            ]

        self.memory_manager = MemoryManager(self.program_config)

        self.tlss += [
            StructuredTool.from_function(
                func=self.memory_manager.search,
                name="long_memory_search",
                description="Ищет информацию в долговременной памяти Акимы."
            ),
            StructuredTool.from_function(
                func=self.memory_manager.remember,
                name="long_memory_remember",
                description="""
    Сохраняет важную информацию о пользователе
    в долговременную память Акимы.
    """
            ),
            StructuredTool.from_function(
                func=self.memory_manager.forget,
                name="long_memory_forget",
                description="Удаляет воспоминание из долговременной памяти."
            ),
            StructuredTool.from_function(
                func=self.memory_manager.get_calendar_events,
                name="long_memory_get_calendar_events",
                description="""Получает список всех событий (включая их повторения), которые произойдут в ближайшие N дней."""
            ),
            StructuredTool.from_function(
                func=self.memory_manager.save_calendar_event,
                name="long_memory_save_calendar_event",
                description="""Сохраняет событие в календаре"""
            ),

            StructuredTool.from_function(
                func=self.memory_manager.get_goals,
                name='get_goals',
                description="""Выгружает все цели со всеми подзадачами из БД и собирает их в модели Pydantic"""
            ),
            StructuredTool.from_function(
                func=self.memory_manager.save_goal,
                name='save_goal',
                description="""Принимает модель создания цели, сохраняет её в БД и возвращает сгенерированный id"""
            ),
            StructuredTool.from_function(
                func=self.memory_manager.toggle_subtask,
                name='toggle_subtask',
                description="""Переключает статус выполнения конкретного шага (подзадачи)"""
            ),
            StructuredTool.from_function(
                func=self.memory_manager.update_goal_status,
                name='update_goal_status',
                description="""Обновляет статус цели (active / done / frozen)"""
            ),
            StructuredTool.from_function(
                func=self.memory_manager.get_goal_by_id,
                name='get_goal_by_id',
                description="""Получает одну цель со всеми её подзадачами по ID"""
            ),
            StructuredTool.from_function(
                func=self.memory_manager.delete_goal,
                name='delete_goal',
                description="""Полностью удаляет цель и все её подзадачи из базы данных"""
            ),
            StructuredTool.from_function(
                func=self.memory_manager.delete_subtask,
                name='delete_subtask',
                description="""Удаляет одну конкретную подзадачу (шаг) по её ID"""
            ),
        ]

        if self.dev:
            model = ChatOpenAI(
                model="z-ai/glm-5.3-flash",
                openai_api_base=api_url,
                openai_api_key=api_key,
            )
        else:

            model = ChatOpenRouter(
                model="z-ai/glm-5.3-flash",
                streaming=False,
                model_kwargs={
                    # Принудительно передаем выбор инструментов в режиме 'auto'
                    # напрямую в обход стандартной валидации LangChain
                    "tool_choice": "auto"
                }
            )


        self.model = model

    async def telegram_callback(self, trigger: LocalTimer):
        self.telegram.send_message(self.telegram_owner_id, f"Таймер {trigger.name} сработал!\n{trigger.message}")

    async def msg_box_callback(self, trigger):
        print("must call msg box show for trigger ", trigger.name)

    async def on_telegram_message(self, msg: dict):
        """
        Коллбэк лонг-поллинга: Рома написал боту в Telegram.
        msg: {chat_id, message_id, from_name, text, date}
        """
        self.telegram.set_typing(msg['chat_id'])
        text = msg["text"]
        try:
            data = {"platform": "telegram", 'is_owner': msg['chat_id'] == self.telegram_owner_id,
                    'datetime': datetime.datetime.now().isoformat(),
                    'hint': """DONT CALL TOOL FOR SEND MESSAGE IN TELEGRAM; your response will be automatically sent back to Telegram.
                    In Telegram, you can format your text using Markdown (Markdown and MarkdownV2 modes). If you want Markdown just place word \"MARKDOWN\" (without \" on first place).

Current Styles:
**Bold text**              —  **bold**
_Italic text_            — _italic_
~~Strikethrough~~          — ~~strikethrough~~
||Spoiler (hidden)||      — ||spoiler text||
`Inline code`            — `code`
[Link](URL)              — [Text](https://example.com)
> Blockquote             — > Quote text (the > character at the start of the line)

Pre-formatted code block with syntax highlighting:
```python
print("Hello World")
```

⚠️ Rules and Limitations (When Markdown Breaks):

1. Spaces at the borders. Formatting symbols must touch the text directly. If there are spaces, the style will not apply:
❌ ** text **
   **text**

2. Special character conflict. In MarkdownV2, the characters _, *, [, ], (, ), ~, `, >, #, +, -, =, |, {, }, ., ! are reserved. If you use them as regular text (e.g., in math formulas or usernames like @user_name), the message will fail to send and trigger an error.
💡 Solution: You must escape them with a backslash: \_, \*, \.

3. Characters inside URLs. If the URL inside the parentheses in [text](URL) contains a closing parenthesis ) or a backslash \, they must be escaped with a backslash, otherwise the link breaks.

4. Overlapping tags. Nesting must be closed in the correct order (like Russian nesting dolls). You cannot close an outer style before an inner one:
❌ **bold _and italic** just italic_
   **bold _and italic_**

                    """}
            content = [{'type': 'text', 'text': json.dumps(data) + ' ' + text}]
            if 'files' in msg and msg['files'] is not None:
                for f in msg['files']:
                    file_data = {'type': 'image', 'url': f.get('url', '')}
                    if f['kind'] == 'image':
                        pass
                    elif f['kind'] == 'document':
                        file_data['type'] = 'file'
                        file_data.pop('url')
                        with open(f['path'], "rb") as fff:
                            encoded = base64.b64encode(fff.read()).decode("utf-8")
                        file_data.update({'base64': encoded, "mime_type": f['mime_type'], 'filename': f['file_name']})
                    elif f['kind'] == 'voice':
                        file_type = ''
                        continue
                    else:
                        continue

                    content.append(file_data)
            elif msg['file'] is not None:
                f = msg['file']
                file_data = {'type': 'image', 'url': f.get('url', '')}
                if f['kind'] == 'image':
                    pass
                elif f['kind'] == 'document':
                    file_data['type'] = 'file'
                    file_data.pop('url')
                    with open(f['path'], "rb") as fff:
                        encoded = base64.b64encode(fff.read()).decode("utf-8")
                    file_data.update({'base64': encoded, "mime_type": f['mime_type'], 'filename': f['file_name']})
                elif f['kind'] == 'voice':
                    file_type = ''
                    file_data = None
                else:
                    file_data = None
                if file_data is not None:
                    content.append(file_data)

            rsl = {'role': 'user', 'content': content}
            log.info(f"[telegram] {text} {str(len(content) - 1) + ' files' if len(content) > 1 else ''}")

            result = await self.send_message(rsl)
            structured = result.get("structured_response")

            if structured is None:
                result = await self.send_system_message(
                    "Ты не вернула structured_response. Ответь СЕЙЧАС строго "
                    "валидным AkimaResponse с answer_parts."
                )
                structured = result.get("structured_response")

            if structured is None:
                answer = "Не смогла сформировать ответ, повтори."
            else:
                answer = "\n\n".join(p.text for p in structured.answer_parts if p.text)

        except Exception as e:
            traceback.print_exc()
            answer = f"Ошибка: {e!r}"
        MAX_RETRIES = 3
        current_attempt = 0

        while current_attempt < MAX_RETRIES:
            try:
                # Пытаемся отправить сообщение пользователю
                is_mark_down = answer.startswith('MARKDOWN')
                if is_mark_down:
                    answer = answer[8:]
                    self.telegram.send_message(msg["chat_id"], answer, parse_mode="Markdown")
                else:
                    self.telegram.send_message(msg["chat_id"], answer)
                # Если улетело без ошибок — выходим из цикла
                break

            except TelegramError as te:
                # Проверяем, что ошибка вызвана именно парсингом Markdown (обычно это Bad Request 400)
                if te.error_code == 400 and "parse entities" in te.description:
                    current_attempt += 1
                    log.warning(
                        f"[telegram] Модель прислала битый Markdown (попытка {current_attempt}/{MAX_RETRIES}). Ругаем её...")

                    if current_attempt >= MAX_RETRIES:
                        # Если попытки кончились, отправляем текст как обычную строку БЕЗ форматирования
                        log.error("[telegram] Модель не смогла исправить разметку. Отправляем plain text.")
                        self.telegram.send_message(msg["chat_id"], answer)  # Без parse_mode
                        break

                    # ПИНАЕМ МОДЕЛЬ ЧЕРЕЗ СИСТЕМНОЕ СООБЩЕНИЕ
                    # Обязательно скармливаем ей точную ошибку из Telegram API, чтобы она поняла, где накосячила
                    error_feedback = (
                        f"Telegram вернул ошибку разметки текста: '{te.description}'. "
                        f"Ты забыла закрыть какой-то символ вроде '*', '_', '`' или скобки! "
                        f"Твой прошлый текст ответа был:\n{answer}\n\n"
                        f"Если ты не хотела использовать Markdown добавь в начало текста \"PLAIN\""
                        f"Срочно переделай ответ, исправь разметку и верни новый валидный AkimaResponse!"
                    )

                    # Заставляем её переписать ответ
                    fix_result = await self.send_system_message(error_feedback)
                    new_structured = fix_result.get("structured_response")

                    if new_structured:
                        answer = "\n\n".join(p.text for p in new_structured.answer_parts if p.text)
                    else:
                        # Если она и на системное ответила криво
                        answer = "Ошибка генерации при исправлении разметки."
                elif te.error_code == 400 and "message text is empty" in te.description:
                    current_attempt += 1
                    log.warning(
                        f"[telegram] Модель прислала пустой текст (попытка {current_attempt}/{MAX_RETRIES}). Ругаем её...")

                    if current_attempt >= MAX_RETRIES:
                        # Если попытки кончились, отправляем текст как обычную строку БЕЗ форматирования
                        log.error("[telegram] Модель не смогла исправить текст.")
                        self.telegram.send_message(msg["chat_id"], "*молчит*")  # Без parse_mode
                        break

                    # ПИНАЕМ МОДЕЛЬ ЧЕРЕЗ СИСТЕМНОЕ СООБЩЕНИЕ
                    # Обязательно скармливаем ей точную ошибку из Telegram API, чтобы она поняла, где накосячила
                    error_feedback = (
                        f"Telegram вернул ошибку текста: '{te.description}'. "
                        f"Ты забыла написать ответ. Если это было запланировано, то верни текст *молчу*"
                        f"Срочно переделай ответ и верни новый валидный AkimaResponse!"
                    )

                    # Заставляем её переписать ответ
                    fix_result = await self.send_system_message(error_feedback)
                    new_structured = fix_result.get("structured_response")

                    if new_structured:
                        answer = "\n\n".join(p.text for p in new_structured.answer_parts if p.text)
                    else:
                        # Если она и на системное ответила криво
                        answer = "Ошибка генерации при исправлении разметки."
                else:
                    log.error(f"[telegram] Другая ошибка Telegram API: {te!r}")
                    self.telegram.send_message(msg["chat_id"], f"[telegram] Ошибка: {te.description}")
                    break

            except Exception as e:
                # На случай прочих сетевых отвалов requests
                log.error(f"[telegram] Непредвиденный сбой при отправке: {e!r}")
                self.telegram.send_message(msg["chat_id"], f"[telegram] send error: {e!r}")
                break

        self.telegram.stop_typing(msg['chat_id'])

    def create_timer(self, name: str, time_in_seconds: int, trigger_message: str, timer_type: TimerType):
        """Call this tool for create timer. For exmaple, if you need create timer on 5 seconds, call this tool. When timer end, system create specific message to user by timer_type
        :arg name - name of timer
        :arg time_in_seconds - time in seconds for timer, for example, 5 means after 5 seconds this trigger will send you a message
        :arg trigger_message - this message show to user when timer done
        :arg timer_type - use this to select timer type. msg_box - at timer end, system will create message box to user about timer_end; telegram - send telegram message at timer end
        """
        self.timer_manager.add_timer(LocalTimer(name, time_in_seconds, trigger_message, timer_type))

    # def _encode_file_to_base64(self, file_path: str) -> tuple[str, str]:
    #     """Внутренний метод: кодирует любой файл в base64 и возвращает (base64_строка, mime_тип)"""
    #     mime_type, _ = mimetypes.guess_type(file_path)
    #     if not mime_type:
    #         mime_type = "application/octet-stream"
    #
    #     with open(file_path, "rb") as file:
    #         encoded_string = base64.b64encode(file.read()).decode("utf-8")
    #
    #     return encoded_string, mime_type
    #
    # async def get_file_by_vision(self, file_path: str) -> str:
    #     """You can send file from the system to find it out. For example, get content from image/audio/video/document files. НЕ НАДО ДЕЛАТЬ ТАЙМЕРЫ ПОСЛЕ НЕЁ"""
    #
    #     # 1. Дубликаты: файл считается "в работе", пока фоновая задача не завершилась
    #     if file_path in self._vision_in_progress:
    #         return "Same file path, wait old operation"
    #
    #     # 2. Читаем файл ДО постановки блокировки: нет файла — выходим без лока
    #     try:
    #         base64_data, mime_type = self._encode_file_to_base64(file_path)
    #     except Exception as e:
    #         return f"Error: cannot read file '{file_path}': {e}"
    #
    #     self._vision_in_progress.add(file_path)
    #
    #     group = mime_type.partition("/")[0]
    #     block_type = group if group in ("image", "audio", "video") else "file"
    #
    #     data = [
    #         {"type": "text", "text": file_path},
    #         {"type": block_type, "base64": base64_data, "mime_type": mime_type},
    #     ]
    #
    #     # 3. Сохраняем ссылку на задачу, чтобы GC её не убил
    #     task = asyncio.create_task(self._bg_process_file_vision(file_path, data))
    #     self._vision_tasks.add(task)
    #     task.add_done_callback(self._vision_tasks.discard)
    #
    #     # 4. Мгновенный ответ текущей цепочке выполнения
    #     return f"Success: File '{file_path}' has been accepted. Processing started in background..."
    #
    # async def _bg_process_file_vision(self, file_path: str, data: list) -> None:
    #     """Фоновая обработка файла зрячим агентом. Лок снимается в finally всегда."""
    #     try:
    #         print(f"[vision] send file: {file_path}")
    #         await self.agent.ainvoke(
    #             # картинки/аудио валидны в user-сообщении, не в system
    #             {"messages": [{"role": "user", "content": data}]},
    #             config=self.config,
    #         )
    #         # наверх отдаём только финальный ответ, а не всю историю сообщений
    #     except Exception as e:
    #         print(f"[vision] error for {file_path}: {e!r}")
    #         try:
    #             await self.trigger_message_ai_result(
    #                 f"Не смогла обработать файл {file_path}: {e}"
    #             )
    #         except Exception:
    #             pass
    #     finally:
    #         # ГЛАВНОЕ: блокировка снимается всегда, даже после исключения
    #         self._vision_in_progress.discard(file_path)
    #         print(f"[vision] lock released: {file_path}")

    async def init(self):
        # if self.checkpointer is None:
        #     if self.program_config['local_storage'] == True:
        #         conn = aiosqlite.connect(self.db_file_path, check_same_thread=False)
        #         self.checkpointer = AsyncSqliteSaver(conn)
        #     else:
        #         DB_URI = f"mysql+aiomysql://{self.program_config['bd_user']}:{self.program_config['bd_password']}@{self.program_config['bd_ip']}:3306/akima_checkpointer"
        #
        #         # 2. Создаем специальный класс-обертку, который умеет сам лечить отвалы сокетов
        #         class ResilientMySQLSaver(AIOMySQLSaver):
        #             async def _get_alive_saver(self):
        #                 """Проверяет соединение перед каждым действием и пересоздает его при отвале"""
        #                 try:
        #                     # Пробуем получить системный курсор, чтобы проверить жива ли база
        #                     if self.conn and hasattr(self.conn, '_ensure_alive'):
        #                         self.conn._ensure_alive()
        #                 except Exception:
        #                     print("[database] Соединение сдохло! Реанимируем чекпоинтер...")
        #                     try:
        #                         await self.__aexit__(None, None, None)
        #                     except Exception:
        #                         pass
        #                     self._cm = None
        #
        #                 # Если контекста нет или сокет упал — создаем заново
        #                 if not hasattr(self, '_cm') or self._cm is None:
        #                     self._cm = AIOMySQLSaver.from_conn_string(DB_URI)
        #                     initialized_saver = await self._cm.__aenter__()
        #                     self.conn = initialized_saver.conn
        #                 return self
        #
        #             # Переопределяем главные асинхронные методы LangGraph, чтобы они шли через проверку сокета
        #             async def aget_tuple(self, config):
        #                 saver = await self._get_alive_saver()
        #                 return await super(ResilientMySQLSaver, saver).aget_tuple(config)
        #
        #             async def aput(self, config, checkpoint, metadata, new_versions):
        #                 saver = await self._get_alive_saver()
        #                 return await super(ResilientMySQLSaver, saver).aput(config, checkpoint, metadata, new_versions)
        #
        #             async def alist(self, config, *, filter=None, before=None, limit=None):
        #                 saver = await self._get_alive_saver()
        #                 return await super(ResilientMySQLSaver, saver).alist(config, filter=filter, before=before,
        #                                                                      limit=limit)
        #
        #         # 3. Инициализируем наш бронебойный чекпоинтер
        #         self.checkpointer = ResilientMySQLSaver(None)
        #         # Первый раз принудительно открываем соединение
        #         await self.checkpointer._get_alive_saver()
        #
        #     await self.checkpointer.setup()

        backend = StateBackend()
        self.timer_manager.init()
        self.agent = create_agent(
            model=self.model,
            tools=self.tlss,
            context_schema=MyContext2,
            response_format=AkimaResponse,
            system_prompt=AKIMA_PROMPT,
            middleware=[SummarizationMiddleware(model=self.model, backend=backend)],
        )
        log.info('initialize cloud model...')
        serializable_events = [event.model_dump(mode="json") for event in self.memory_manager.get_calendar_events()]

        data = {
            'current_datetime': datetime.datetime.now().isoformat(),
            'events': serializable_events
        }

        response = await self.send_system_message(
            f"{json.dumps(data)} .this is a init message to load all system. First, you must load all information from your memory and save to short term memory information what you think is necessery, like user name end etc. You can do what u want now, like load something from logn term memory calling `memory_recall` or files. Please, return default AkimaResponse wuth no text but with emotional")
        data = response["structured_response"]
        return data.answer_parts

    def generate_info_data(self) -> dict:
        return {
            # Имя текущего пользователя в системе
            "username": getpass.getuser(),
            # Сетевое имя компьютера (hostname)
            "computer_name": platform.node(),
            # Краткое название ОС (Windows, Linux, Darwin для macOS)
            "os_name": platform.system(),
            # Полная версия ОС со всеми обновлениями
            "os_release": platform.platform(),
            "current_datetime": datetime.datetime.now().isoformat()

        }

    async def send_system_message(self, content):
        return await self.agent.ainvoke(
            {"messages": [{"role": "system", "content": f'[{json.dumps(self.generate_info_data())}] ' + content}]},
            config=self.config, timeout=120.0)

    async def send_message(self, content):

        data = {
            "current_datetime": datetime.datetime.now().isoformat(),
        }
        return await self.agent.ainvoke({"messages": content},
                                        config=self.config, timeout=120.0)

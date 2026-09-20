import asyncio
import base64
import datetime
import json
import os
import platform
import traceback
import uuid

import aiomysql
import aiosqlite
from deepagents.backends import StateBackend
from langchain.agents import create_agent
from langchain.agents.middleware import SummarizationMiddleware
from langchain_core.tools import StructuredTool
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.mysql.aio import AIOMySQLSaver
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from memory.mmanager import MemoryManager
from modules.internet import InternetSearch
from modules.memory import AkimaMemoryManager
from modules.selftrigger import TimerManager
from modules.simple_tool_manager import get_tools
from modules.telegram_tool import TelegramTool
from schemas import MyContext2, AkimaResponse, LocalTimer, TimerType
from utils.strings import AKIMA_PROMPT


class Akima:

    def __init__(self, api_key, api_url, config={}):
        self.config = {"configurable": {"thread_id": str(uuid.uuid4())}}
        self.checkpointer = None
        self.program_config = config

        model = ChatOpenAI(
            model="z-ai/glm-5.3-flash",
            base_url=api_url,
            api_key=api_key,
        )

        self.model = model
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
            print('telegram disabled')
        else:
            self.telegram_owner_id = os.getenv('TELEGRAM_OWNER_ID')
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
        ]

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
                    'hint': """in telegram you can use MarkDown5 text style.\nFor example: 
                    *bold text*
                    _italic text_
                    [text](URL)
                    `inline fixed-width code`
                    ```pre-formatted fixed-width code block```
                    and etc.
                    """}
            content = [{'type': 'text', 'text': json.dumps(data) + ' ' + text}]
            if 'files' in msg and msg['files'] is not None:
                for f in msg['files']:
                    file_data = {'type': 'image', 'url': f.get('url', '')}
                    if f['kind'] == 'document':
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
                if f['kind'] == 'document':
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
            if len(str(content)) <= 250:
                print(f"[telegram]", rsl)
            else:
                print(f"[telegram]", str(rsl)[len(str(data)):len(str(data)) + 250])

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
        try:
            self.telegram.send_message(msg["chat_id"], answer, parse_mode="Markdown")
        except Exception as e:
            self.telegram.send_message(msg["chat_id"], f"[telegram] send error: {e!r}")
            print(f"[telegram] send error: {e!r}")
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
        if self.checkpointer is None:
            if self.program_config['local_storage'] == True:
                conn = aiosqlite.connect(self.db_file_path, check_same_thread=False)
                self.checkpointer = AsyncSqliteSaver(conn)
            else:
                conn = await aiomysql.connect(
                    host=self.program_config['bd_ip'],
                    port=3306,
                    user=self.program_config['bd_user'],
                    password=self.program_config['bd_password'],
                    db="akima_checkpointer",
                    autocommit=True  # Важно!
                )
                # 2. Инициализируем MySQL чекпоинтер
                self.checkpointer = AIOMySQLSaver(conn)
            await self.checkpointer.setup()

        backend = StateBackend()
        self.timer_manager.init()
        self.agent = create_agent(
            model=self.model,
            tools=self.tlss,
            context_schema=MyContext2,
            response_format=AkimaResponse,
            # middleware=[log_response, log_response1,ClearContextMiddleware(), SummarizationMiddleware(model=self.model, backend=backend)],
            system_prompt=AKIMA_PROMPT,
            middleware=[SummarizationMiddleware(model=self.model, backend=backend)],
            checkpointer=self.checkpointer,
        )
        print('initialize cloud model...')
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
            "username": os.getlogin()
            if hasattr(os, "getlogin")
            else os.environ.get("USERNAME") or os.environ.get("USER"),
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

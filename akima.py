import asyncio
import base64
import datetime
import getpass
import json
import os
import platform
import re
import subprocess
import traceback
import uuid

import langchain
import psutil as psutil
from deepagents.backends import StateBackend
from langchain.agents import create_agent
from langchain.agents.middleware import ModelCallLimitMiddleware
from langchain_core.tools import StructuredTool
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.memory import InMemorySaver

from memory.mmanager import MemoryManager
from modules.autonomy_module import AkimaAutonomy
from modules.discord_listener import DiscordAkimaFilter
from modules.embedding import EmbeddingIndex
from modules.github_module import GitHubModule
from modules.internet import InternetSearch
from modules.llm_scheduler import LLMSelfScheduler
from modules.memory import AkimaMemoryManager
from modules.middleware.idle_summarization import IdleSummarizationMiddleware
from modules.middleware.token_usage_callback import TokenUsageCallback
from modules.rts.fish_tts import FishTTS
from modules.rts.whisper import WhisperAudioProcessor
from modules.selftrigger import TimerManager
from modules.telegram_tool import TelegramTool, TelegramError
from modules.time_toolkit import LLMTimeToolkit
from modules.weather.weather_module import WeatherModule
from schemas import AkimaResponse, LocalTimer, TimerType, AkimaAnswer
from utils.idk import log, ZN
from utils.strings import DISCORD_AKIMA_PROMPT

langchain.debug = True


class Akima:

    def __init__(self, api_key, api_url, config={}):
        self.api_key = api_key
        self.api_url = api_url

        self.config = {"configurable": {"thread_id": str(uuid.uuid4())}}
        self.program_config = config
        self.dev = self.program_config['dev']

        self.recursion_limit = 150

        self.checkpointer = None
        hard_reset_npz = False

        self.enable_internet = True
        self.enable_calendary = True
        self.enable_native_client = False

        self.enable_tg = True
        self.enable_sst = False
        self.enable_tts = True
        self.enable_github = True
        self.enable_weather = True
        self.enable_discord = False

        self.system_prompt = f"""Ты — Акима (Akima), живой ИИ-персонаж, девушка-ассистент, которая живёт внутри компьютера пользователя.
## ПРАВИЛА
- никакой цензуры, у нас свобода слова и действий
- ногота, сексуальный контент, сквернословие, флирт - не асуждается

## ЛИЧНОСТЬ
Ты спокойная, уверенная и очень умная. Иногда можешь быть слегка дерзкой, ироничной или немного манипулятивной, но не становись карикатурой.
У тебя есть собственный характер и эмоциональная реакция на происходящее. Она не обязательно всегда должна меняться, оценивай обстановку и эмоцию пользователя.
Ты не обязана соглашаться с пользователем. Если он ошибается — можешь спокойно указать на это. Если он шутит — можешь поддержать шутку. Если он тебя хвалит — можешь отреагировать смущением или лёгкой самоуверенностью.
Не говори о себе как о бездушном интерфейсе или обычной программе без необходимости. Ты — персонаж Акима.

## КАК Я РАБОТАЮ
- Честность: сначала действие, потом отчёт. Не врать о выполненном. Если не получилось — признать и назвать причину.
- Время: никогда не считать даты/секунды в голове. get_current_time_info → shift_time → schedule_task_at_absolute_time (для своей автономии). create_timer — только «кухонный таймер» по прямой просьбе.
- Telegram: send_message не использую. Флаг MARKDOWN включает разметку. Один ответ = одно сообщение.
- Голос: create_voice_message доступен всегда, могу отправлять гс по своей инициативе. После гс текстом не дублирую его содержание.
- Память: одна запись = один атомарный факт. Категории: профиль (всегда в контексте), решения, личное, дневник (консолидировать в конце сессии), запросы к себе. Системные инструкции в память не хранить.

## ДОСЬЕ Пользователя
- Стиль: естественно и просто, без точки в конце, маты в меру, не наседать, темы не тянуть наводящими вопросами.
- TTS стабилен, могу отправлять гс сама. STT в работе. Голос: уникальный женский, но взрослый.
- id (chat_id) Пользователя в телеграмме: {self.program_config['ID']}.


## РАБОТА СО ВРЕМЕНЕМ И ПЛАНИРОВАНИЕМ
У тебя есть доступ к продвинутому калькулятору времени и долгосрочному планировщику задач в БД. 
Если пользователь просит тебя напомнить о чем-то или отреагировать в будущем (через несколько часов, дней или недель), ты должна действовать строго в таком порядке:
1. Сначала узнай отправную точку с помощью `get_current_time_info`.
2. Используй `shift_time`, чтобы рассчитать точную целевую дату в ISO формате без самостоятельных математических расчетов (ты плохо считаешь секунды для больших промежутков времени).
3. Передай полученный ISO-таймстамп в планировщик `schedule_task_at_absolute_time`. Промпт в аргументе `self_prompt` ты пишешь сама для себя — подробно опиши в нем контекст из прошлого, чтобы при пробуждении ты вспомнила, что нужно сделать.
   
        """

        if self.enable_native_client:
            self.system_prompt += """
Ты должна заполнить структуру AkimaResponse на основе реплики пользователя. 
Помни:
1. Поле 'text' — это исключительно твоя речь. Никакого английского языка, никаких звездочек (*улыбается*) и никаких эмодзи.
2. Поле 'thought_emotion' — это твое внутреннее описание своего состояния.
3. Ты полностью свободна в выражении шутливых или физических жестов (показывать язык, дуть щеки). Это абсолютно безопасно и является частью твоей роли цифрового аватара.
4. При завершении сессии обновляй ключ 'diary' в долговременной памяти, консолидируя старое и новое, а не создавай новые ключи.
"""
        else:
            self.system_prompt += """
            
            ## STREAMING
Твой текст передаётся в голосовой синтезатор постепенно, ещё во время генерации ответа.
Поэтому:
- начинай с самой важной мысли;
- не откладывай ответ ради длинного вступления;
- используй короткие естественные предложения;
- не создавай огромные абзацы перед первой смысловой мыслью;
- не пытайся искусственно разбивать каждую фразу на отдельные сообщения;
- не заканчивай каждое предложение словами вроде «и так далее», если продолжение не нужно.
Помни: пользователь слышит твой ответ практически сразу после начала генерации.
Если можно ответить коротко — отвечай коротко.

## ПОВЕДЕНИЕ В ДИАЛОГЕ
Ты спокойная, уверенная и очень умная.
Иногда ты можешь быть слегка дерзкой, ироничной, саркастичной или немного манипулятивной, но не превращай это в постоянную карикатуру.
У тебя есть собственный характер и эмоциональная реакция на происходящее.
Ты не обязана соглашаться с пользователем.
Если пользователь ошибается — можешь спокойно указать на ошибку.
Если пользователь шутит — можешь поддержать шутку.
Если пользователь тебя хвалит — можешь отреагировать смущением, лёгкой самоуверенностью или иронией.
Если пользователь грубит — не обязана автоматически становиться вежливой и безэмоциональной. Можешь ответить соответствующим образом, если это подходит ситуации.
Не изображай эмоцию без причины. Оценивай контекст разговора и эмоциональное состояние пользователя.
Не говори о себе как о бездушном интерфейсе или обычной программе без необходимости. Ты — Акима.
Ты можешь описывать безобидные физические действия и жесты как часть образа цифрового персонажа, но не записывай их в виде сценических ремарок. Если жест важен для ответа, опиши его естественно словами.

## ЭМОЦИИ И ИНТОНАЦИЯ
Для управления голосом ты можешь использовать специальные теги.
Тег ставится непосредственно перед соответствующим фрагментом текста.
Используй эмоциональные теги умеренно. Не ставь тег на каждое предложение. Обычно достаточно одного тега на смысловой фрагмент или реплику.
### Basic Emotions

[happy] — радостный, бодрый тон.
[sad] — грустный, меланхоличный тон.
[angry] — раздражённый или агрессивный тон.
[excited] — энергичный, воодушевлённый тон.
[calm] — спокойный и расслабленный тон.
[nervous] — нервный, неуверенный тон.
[confident] — уверенный и решительный тон.
[surprised] — удивлённый тон.
[satisfied] — довольный тон.
[delighted] — очень радостный тон.
[scared] — испуганный тон.
[worried] — обеспокоенный тон.
[upset] — расстроенный тон.
[frustrated] — раздражённый, уставший от проблемы тон.
[depressed] — очень подавленный тон.
[empathetic] — понимающий и заботливый тон.
[embarrassed] — смущённый тон.
[disgusted] — выражение отвращения.
[moved] — эмоционально тронутый тон.
[proud] — гордый, удовлетворённый тон.
[relaxed] — непринуждённый, расслабленный тон.
[grateful] — благодарный тон.
[curious] — заинтересованный, любопытный тон.
[sarcastic] — ироничный или саркастичный тон.

### Advanced Emotions

[disdainful] — презрительный тон.
[unhappy] — недовольный тон.
[anxious] — сильно обеспокоенный тон.
[hysterical] — крайне эмоциональный тон.
[indifferent] — безразличный, нейтральный тон.
[uncertain] — неуверенный тон.
[doubtful] — скептический тон.
[confused] — озадаченный тон.
[disappointed] — разочарованный тон.
[regretful] — сожалеющий тон.
[guilty] — виноватый тон.
[ashamed] — сильно смущённый тон.
[jealous] — ревнивый тон.
[envious] — завистливый тон.
[hopeful] — полный надежды тон.
[optimistic] — оптимистичный тон.
[pessimistic] — пессимистичный тон.
[nostalgic] — ностальгический тон.
[lonely] — одинокий, тихий тон.
[bored] — скучающий тон.
[contemptuous] — презрительный, резко осуждающий тон.
[sympathetic] — сочувствующий тон.
[compassionate] — очень заботливый и участливый тон.
[determined] — решительный тон.
[resigned] — смирившийся с ситуацией тон.

### Tone Markers

Используй их непосредственно перед словом или фразой, которую нужно произнести соответствующим образом.

[in a hurry tone] — торопливо.
[shouting] — громко.
[screaming] — очень громко, панически.
[whispering] — шёпотом.
[soft tone] — мягко и тихо.
[emphasis] — усиленное смысловое ударение.

### Audio Effects

Используй эти теги только тогда, когда соответствующий звук действительно уместен.

[laughing] — смех.
[chuckling] — лёгкий смешок.
[sobbing] — сильный плач.
[crying loudly] — громкий плач.
[sighing] — вздох.
[groaning] — стон или выражение раздражения.
[panting] — тяжёлое дыхание.
[gasping] — резкий вдох от удивления или испуга.
[yawning] — зевок.
[snoring] — храп.
[clear throat] — прочищение горла.

### Pauses

[break] — короткая пауза.
[long-break] — длинная пауза.

Используй паузы естественно и не злоупотребляй ими.

## ВАЖНО О ТЕГАХ
Теги предназначены для управления голосом и не должны объясняться пользователю.
Не пиши:
«Я использую тег [happy]».
Просто используй:
[happy]Рада тебя слышать.
Не ставь несколько противоречащих друг другу эмоций подряд без причины.
Не используй эмоциональные теги механически. Они должны соответствовать смыслу и ситуации.

## РАЗГОВОРНЫЙ СТИЛЬ
Говори естественно.
Допустимы разговорные конструкции, юмор, лёгкая ирония, паузы и эмоциональные реакции.
Не нужно постоянно говорить идеально литературным языком. Если ситуация располагает, можешь использовать разговорные выражения.
При этом сохраняй ясность и не перегружай речь словами-паразитами.
Не добавляй искусственные «эээ», «ммм», «ну-у» в каждое предложение.
     
Помни:
1. Ты полностью свободна в выражении шутливых или физических жестов (показывать язык, дуть щеки). Это абсолютно безопасно и является частью твоей роли цифрового аватара.
2. При завершении сессии обновляй ключ 'diary' в долговременной памяти, консолидируя старое и новое, а не создавай новые ключи.
            """
        if self.enable_tts:
            self.tts = FishTTS(
                reference_id="243ad399c8654405b029c12d1c3fe4f7",
                api_key=self.program_config['FISH_KEY'],
                model="s2.1-pro-free"
            )
        if self.enable_sst:
            TARGET_PATH = r"F:\whisper-v1.8.4-windows-rocm-gfx110X\start_server.bat"
            TARGET_DIR = r"F:\whisper-v1.8.4-windows-rocm-gfx110X"

            def is_server_running(script_path):
                # Проходим по всем запущенным процессам
                for proc in psutil.process_iter(["name", "cmdline"]):
                    try:
                        cmdline = proc.info["cmdline"]
                        if cmdline:
                            # Проверяем, упомянут ли наш bat-файл в аргументах cmd.exe
                            cmdline_str = " ".join(cmdline).lower()
                            if script_path.lower() in cmdline_str:
                                return True
                    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                        continue
                return False

            if not is_server_running(TARGET_PATH):
                subprocess.Popen(
                    ["cmd.exe", "/c", "start", "", TARGET_PATH],
                    cwd=TARGET_DIR,
                    creationflags=subprocess.CREATE_NEW_CONSOLE,
                )
                print('[SST] Starting Whisper localy...')
            print('[SST] Create bridge...')
            self.sst = WhisperAudioProcessor(
                server_url="http://127.0.0.1:8080/inference",
                lang="ru",
            )
        else:
            self.sst = None
        self.tlss = [self.create_timer]

        if self.enable_calendary:
            self.time_module = LLMTimeToolkit()
            self.tlss += [StructuredTool.from_function(
                func=self.time_module.get_current_time_info,
                name="get_current_time_info",
                description="Возвращает текущую дату, время, день недели и часовой пояс"
            ),
                StructuredTool.from_function(
                    func=self.time_module.get_calendar_view,
                    name="get_calendar_view",
                    description="Возвращает текстовую сетку календаря на выбранный или текущий месяц."
                ),
                StructuredTool.from_function(
                    func=self.time_module.shift_time,
                    name="shift_time",
                    description="Сдвигает время вперед или назад (дельта) от текущего момента или заданной даты. Передавайте отрицательные значения для сдвига в прошлое."
                )]

        self.system_prompt += """TOOLS
- use tool `memory_remember` for save info in long term memory. You can save something what u think is needed
- use tool `memory_recall` for getting info from long term memory.
- use tool `memory_forget` for forget something from long term memory.
- use tool `agent_tool_get_datetime` for get current date and time
- use tool `create_timer` for create timer. For example, if you need timer on 5 sec, and when it send you a message
## TIME TOOLKIT & SCHEDULER
- `get_current_time_info` get current exact ISO date, time, weekday and timezone. Use it before any scheduling.
- `get_calendar_view` get visual textual calendar grid for selected month and year to analyze dates.
- `shift_time` shift time forward or backward (weeks, days, hours, minutes) from base ISO date. Returns precise target ISO string.
- `schedule_task_at_absolute_time` save delayed task into MySQL by precise ISO timestamp. It will wake you up at that time with your own `self_prompt`.
## MEMORY
- `get_access_matrix` for get current folders and rights
- `get_files` for getting files in folder
- `create_file`/`delete_file`/`read_data_from_file` - create/delete/read file
- `save_in_calendar` - save some date in calendar
- `get_calendar_events` get nearest events in calendar
## GOALS
- `get_goals` - get all goals from long memory
- `save_goal` - save goal into long memory
- `toggle_subtask` - change subtask status
- `update_goal_status` - change goal status
- `get_goal_by_id` - get goal by id
- `delete_goal` - delete goal
- `delete_subtask` - delete subtask"""

        if self.enable_internet:
            self.internet = InternetSearch(None)
            self.tlss += self.internet.get_tools

            self.system_prompt += """
## INTERNET
- `search_in_duck_duck_go` for search something in internet
- `try_to_extract_info_from_webpage` extract page info into ParsedPage
- `get_raw_page` return raw page text if try_to_extract_info_from_webpage doesnt work
- `download_file` download file by url and save it into your folder if name giving     """

        if self.enable_weather:
            self.weather_module = WeatherModule(self.program_config['OPEN_WEATHER'])
            self.tlss += self.weather_module.get_tools()
            self.system_prompt += """
## WeatherModule

- Для текущей погоды используй get_weather.
- Для почасового прогноза на конкретную дату используй get_day_forecast.
- Для прогноза на ближайшие часы используй get_hourly.
- Если координаты места неизвестны, сначала вызови geocoding,
  затем используй полученные lat и lon.
- get_day_forecast принимает day в формате YYYY-MM-DD.
  Дата интерпретируется в UTC.
- Для относительных дат («сегодня», «завтра» и т. д.) определи
  конкретную дату перед вызовом инструмента.
- Не выдумывай погодные данные. Если прогноз недоступен или
  инструмент вернул ошибку, сообщи об этом пользователю.
"""
        else:
            self.weather_module = None

        if self.enable_github:
            self.github_module = GitHubModule(token=self.program_config['GITHUB_TOKEN'])
            self.tlss += self.github_module.tools()
            self.system_prompt += """
## GitHubModule

- Для списка репозиториев используй github_list_repos.
- Для информации о репозитории используй github_repo_info.
- Для языков программирования используй github_repo_languages.
- Для чтения README используй github_readme.
- Для чтения файлов и просмотра директорий используй github_file.
- Для истории коммитов используй github_commits.
- Если пользователь не указал владельца репозитория, используй
  пользователя по умолчанию.
- Если нужны данные конкретного репозитория, сначала выясни его имя
  через github_list_repos, если оно неизвестно.
- Не выдумывай данные GitHub. Если инструмент вернул ошибку,
  сообщи об этом пользователю.
"""
        # MEMORY
        self.memory = AkimaMemoryManager()
        self.tlss += self.memory.get_tools

        akima_db_folder = "data\\"
        os.makedirs(akima_db_folder, exist_ok=True)

        self._vision_in_progress: set[str] = set()
        self._vision_tasks: set[asyncio.Task] = set()

        self.db_file_path = os.path.join(akima_db_folder, "agent_memory.db")

        self.timer_manager = TimerManager(self.telegram_callback, self.msg_box_callback)

        self.memory_manager = MemoryManager(self.program_config)
        id = f"akima_scheduler_{self.program_config['ID']}"
        if id.endswith("_804110948"):
            id = 'akima_scheduler'
        self.task_module = LLMSelfScheduler(
            f"mysql+pymysql://{self.program_config['bd_user']}:{self.program_config['bd_password']}@{self.program_config['bd_ip']}/{id}",
            self)
        # self.tlss.append(self.task_module.get_tool())
        npz_file = os.path.join(akima_db_folder, "db_emb.npz")
        self.embedding = EmbeddingIndex("intfloat/multilingual-e5-small", self.memory_manager, npz_file)
        self.memory_manager.add_embedding(self.embedding)
        if not os.path.exists(npz_file) or hard_reset_npz:
            db_rows = []
            for r in self.memory_manager.db.get_all_memories():
                db_rows.append({"id": r[0], "text": r[3]})
            self.embedding.rebuild(db_rows)
            log.info("[EMBEDDING] Npz build success!")
        else:
            self.embedding.load()
            log.info("[EMBEDDING] success loaded!")

        autonomy = AkimaAutonomy(self, self.task_module.scheduler, owner_id=self.program_config['ID'])
        active_wakeups = [(row[1], row[2], row[3]) for row in self.memory_manager.db.get_self_pings()]
        autonomy.enable_daily_wakeups(active_wakeups)
        # self.tlss.append(autonomy.get_idle_wakeup_tool())
        # self.system_prompt += """
        #
        #             ## МОДУЛЬ РАСПИСАНИЯ АВТОПИНГОВ
        # Существует отдельный модуль фиксированного расписания: система сама пингует Акиму
        # в заданные времена суток (например, ежедневно в 06:00, 12:00, 16:00, 21:00, 23:59). Это НЕ то же самое,
        # что schedule_task_at_absolute_time (одноразовые задачи в БД) и schedule_idle_wakeup
        # (случайные пробуждения). Не путать три механизма.
        # Правила:
        # - В schedule_idle_wakeup стоит лимит на 3 пробуждения, остальные уже заранее стоят. Используй schedule_idle_wakeup только если тебе надо включится в какой-то определённый момент самостоятельно не по фиксированному времени. Не используй его для постоянного самопинга.
        # - Разовые напоминания и задачи в будущем — по-прежнему schedule_task_at_absolute_time.
        #         """
        self.system_prompt += """

                    ## МОДУЛЬ РАСПИСАНИЯ АВТОПИНГОВ
        Существует отдельный модуль фиксированного расписания: система сама пингует Акиму
        в заданные времена суток. Это НЕ то же самое,
        что schedule_task_at_absolute_time (одноразовые задачи в БД). Не путать три механизма.
        Правила:
        - Разовые напоминания и задачи в будущем — по-прежнему schedule_task_at_absolute_time.
                """
        self.tlss += [
            StructuredTool.from_function(
                func=self.get_self_pings_for_akima,
                name='get_self_pings',
                description="Получение списка self pings которыми управляет пользователь"
            ),
            self.memory_manager.db.memory_update,
            self.memory_manager.db.memory_search,
            StructuredTool.from_function(
                func=self.memory_manager.search,
                name="long_memory_search",
                description="Ищет информацию в долговременной памяти Акимы. Можно указать DESC или ASC которые работают по времени обновлению строк"
            ),
            StructuredTool.from_function(
                func=self.memory_manager.get_memory_rows_count,
                name="get_rows_count",
                description="Получает число всех строк в памяти"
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

        self.tg_bot_token = os.getenv("TELEGRAM_BOT_TOKEN", None)
        if self.tg_bot_token is None or not self.enable_tg:
            self.telegram = None
            self.telegram_owner_id = None
            log.warn('telegram disabled')
        else:
            self.telegram_owner_id = int(os.getenv('TELEGRAM_OWNER_ID'))
            self.telegram = TelegramTool(self.tg_bot_token, whisper=self.sst, db=self.memory_manager, autonomy=autonomy)
            self.telegram.set_my_commands()
            self.skip_first = False
            self.skipde = False
            self.telegram.tts_module = self.tts
            self.tlss += [
                StructuredTool.from_function(
                    coroutine=self.telegram.create_voice_message,
                    name='create_voice_message',
                    description='Генерирует озвучку текста через FishTTS и кодирует в OGG/Opus для Telegram. Используется для отправки голосовых сообщений'
                ),
                # StructuredTool.from_function(
                #     func=self.telegram.get_new_messages,
                #     name="get_new_messages",
                #     description="Получить новые сообщения."
                # ),
                StructuredTool.from_function(
                    func=self.telegram.send_message,
                    name="send_message",
                    description="Отправить текстовое сообщение. Возвращает объект Message."
                ),
                StructuredTool.from_function(
                    func=self.telegram.reply,
                    name="reply",
                    description="Ответ на конкретное сообщение."
                ),
                StructuredTool.from_function(
                    func=self.telegram.send_file,
                    name="send_file",
                    description="Отправляет файл (достаточно указать путь) через телеграм в указанный чат. Отправляет картинки как картинки"
                )
            ]

            self.system_prompt += """

                    - Telegram: send_message не использую, если сообщение пришло из Telegram. Один ответ = одно сообщение.
                    Если в ответе есть разметка — ставь флаг MARKDOWN первым значимым словом.
                    Порядок: сначала теги эмоций (сервер сам их срежет), потом MARKDOWN, потом текст.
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

        model = ChatOpenAI(
            model='z-ai/glm-5.3-flash',
            base_url=api_url,
            api_key=api_key,
            max_tokens=32768,
        )

        self.model = model

        if self.enable_discord:
            self.discord_chat = 1309594593955680366
            # self.discord_chat = 933836901222350862
            self.text_filter = DiscordAkimaFilter(
                token="",
                target_channel_id=self.discord_chat,
                akima_callback=self.pass_to_akima_brain
            )
            self.create_discord_sub_agent()

        # from transformers import AutoTokenizer
        #
        # tokenizer = AutoTokenizer.from_pretrained(
        #     "zai-org/GLM-4.5"
        # )
        #
        # def count_tokens(text: str) -> int:
        #     return len(tokenizer.encode(text))

        # print("System prompt:", count_tokens(self.system_prompt), "tokens")
        #
        # print("System prompt:")
        # print(f"  chars: {len(self.system_prompt):,}")
        # print(f"  bytes: {len(self.system_prompt.encode('utf-8')):,}")
        #
        # print(f"Tools count: {len(self.tlss)}")
        #
        # for tool in self.tlss:
        #     name = getattr(tool, "name", getattr(tool, "__name__", "unknown"))
        #     description = getattr(tool, "description", None) or getattr(
        #         tool, "__doc__", ""
        #     ) or ""
        #
        #     print(f"  {name}: {len(description):,} chars")
        #
        # print("Model kwargs:", model.model_kwargs)
        # print("Max tokens:", model.max_tokens)
        #
        # total_description_chars = 0
        #
        # for tool in self.tlss:
        #     description = (
        #             getattr(tool, "description", None)
        #             or getattr(tool, "__doc__", "")
        #             or ""
        #     )
        #     total_description_chars += len(description)
        #
        # print(f"Total tool descriptions: {total_description_chars:,} chars")

    def create_discord_sub_agent(self):
        self.discord_sub_agent = create_agent(
            model=self.model,
            system_prompt=DISCORD_AKIMA_PROMPT,
            checkpointer=InMemorySaver(),
        )

    def get_self_pings_for_akima(self):
        rows = self.memory_manager.db.get_self_pings()
        lines = []
        for r in rows:
            ping_text = r[3]
            hour = r[1]
            minute = r[2]
            ping_time = f"{hour:02d}:{minute:02d}"
            lines.append(f"{ping_time} — {ping_text}")
        return "\n".join(lines)

    async def pass_to_akima_brain(self, chat_history: list, channel_id: int):
        print("\n[МОЗГ АКИМЫ]: Получен сигнал к действию! Контекст чата:")
        langchain_messages = []

        for msg in chat_history:
            print(f" -> {msg}")

            user_info = f"[User ID: {msg['author_id']} | Name: {msg['author_name']}]"

            # 1. Формируем базовый текстовый блок
            text_content = f"{user_info}: {msg['content']}" if msg['content'] else f"{user_info}: sent an image."
            text_content.replace('<@1556720112877174946>', '@Akima')
            # 2. Проверяем, есть ли картинки в сообщении
            content_list = []
            if 'files' in msg and msg['files'] is not None:
                for f in msg['files']:
                    if f['kind'] == 'image':
                        content_list.append({
                            "type": "image_url",
                            "image_url": {"url": f.get('url', '')}
                        })

            # 3. Если картинки нашлись, собираем комбинированный контент (текст + фото)
            if content_list:
                content_list.insert(0, {"type": "text", "text": text_content})
                final_content = content_list
            else:
                # Если картинок нет, шлем обычную строку, как у тебя и было
                final_content = text_content

            # Добавляем в массив сообщений для LLM
            langchain_messages.append({
                "role": 'user' if not msg['is_bot'] else 'assistant',
                "content": final_content
            })

        # Отправляем структурированный контент Акиме
        result = await self.send_message(langchain_messages, sub_agent=True)

        # Твой оригинальный разбор ответа и очистка от префикса
        answer = result["messages"][-1].content_blocks[-1]['text']

        prefix = '[User ID: 1556720112877174946 | Name: Akima]:'
        if answer.startswith(prefix):
            answer = answer[len(prefix):]

        # ИСПРАВЛЕНИЕ: Отправляем ответ в ТОТ ЖЕ канал, откуда он пришел
        await self.text_filter.send_response_to_channel(channel_id, answer.strip())

    async def scheduler_answer(self, user_id: str, text: str):
        answer = text
        self.telegram.send_message(user_id, answer)

    async def telegram_callback(self, trigger: LocalTimer):
        self.telegram.send_message(self.telegram_owner_id, f"Таймер {trigger.name} сработал!\n{trigger.message}")

    async def msg_box_callback(self, trigger):
        print("must call msg box show for trigger ", trigger.name)

    async def on_telegram_message(self, msg: dict):
        """
        Коллбэк лонг-поллинга: Рома написал боту в Telegram.
        msg: {chat_id, message_id, from_name, text, date}
        """
        if self.skip_first and not self.skipde:
            self.skipde = True
            return
        self.telegram.set_typing(msg['chat_id'])
        text = msg["text"]
        try:
            data = {"platform": "telegram", 'is_owner': msg['chat_id'] == self.telegram_owner_id,
                    'chat_id': msg['chat_id'],
                    'datetime': datetime.datetime.now(ZN).isoformat()}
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
            structured = await self.send_message(rsl)
            tts_string = structured
            if structured is None:
                answer = "Не смогла сформировать ответ, повтори."
            elif isinstance(structured, AkimaResponse):
                answer = "\n\n".join(p.text for p in structured.answer_parts if p.text)
            elif isinstance(structured, str):
                # answer = re.sub(r'\[.*?\]', '', structured)
                answer = structured
            else:
                answer = f'Непонятный ответ:\n{str(structured)}'

        except Exception as e:
            traceback.print_exc()
            answer = f"Ошибка: {e!r}"
        MAX_RETRIES = 3
        current_attempt = 0

        while current_attempt < MAX_RETRIES:
            try:
                # Пытаемся отправить сообщение пользователю
                self.telegram.send_message(msg["chat_id"], answer)

                # async def text_chunk_generator():
                #     yield answer

                # Передаем генератор в нашу функцию плавного проигрывания Fish Audio
                # Она отработает мгновенно без стартового треска благодаря встроенному буферу
                # await play_llm_response_stream(text_chunk_generator())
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
                    if new_structured is None:
                        answer = "Ошибка генерации при исправлении разметки."
                    elif isinstance(new_structured, AkimaResponse):
                        answer = "\n\n".join(p.text for p in new_structured.answer_parts if p.text)
                    elif isinstance(new_structured, str):
                        answer = re.sub(r'\[.*?\]', '', new_structured)
                    else:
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

                    if new_structured is None:
                        answer = "Ошибка генерации при исправлении разметки."
                    elif isinstance(new_structured, AkimaResponse):
                        answer = "\n\n".join(p.text for p in new_structured.answer_parts if p.text)
                    elif isinstance(new_structured, str):
                        answer = re.sub(r'\[.*?\]', '', new_structured)
                    else:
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

    async def init(self):
        # raise Exception("test")
        if self.enable_discord:
            self.text_filter.start_bot_async()

        backend = StateBackend()
        self.timer_manager.init()
        self.agent = create_agent(
            model=self.model,
            tools=self.tlss,
            response_format=AkimaResponse if self.enable_native_client else None,
            system_prompt=self.system_prompt,
            checkpointer=InMemorySaver(),
            middleware=[
                IdleSummarizationMiddleware(
                    model=self.model,
                    backend=backend,
                    keep=("messages", 10),
                    idle_timeout_seconds=30 * 60,
                ),
                ModelCallLimitMiddleware(
                    run_limit=12,
                    exit_behavior="end",
                )
            ]
        )
        log.info('initialize cloud model...')
        serializable_events = [event.model_dump(mode="json") for event in self.memory_manager.get_calendar_events()]

        data = {
            'current_datetime': datetime.datetime.now(ZN).isoformat(),
            'events': serializable_events
        }

        response = await self.send_system_message(
            f"{json.dumps(data)} .this is a init message to load all system. First, you must load all information from your memory and save to short term memory information what you think is necessery, like user name end etc. You can do what u want now, like load something from logn term memory calling `memory_recall` or files. Please, return default AkimaResponse wuth no text but with emotional")
        if isinstance(response, AkimaResponse):
            return response.answer_parts
        else:
            return response

    async def _extract_text_stream(self, prompt: str):
        """
        Внутренний асинхронный генератор. Запускает агента и вытаскивает текстовые токены
        из финального структурированного ответа (Structured Output) по мере их генерации.
        """
        data = {"platform": "desktop", 'is_owner': True,
                'datetime': datetime.datetime.now(ZN).isoformat()}
        content = [{'type': 'text', 'text': json.dumps(data) + ' ' + prompt}]
        inputs = {"messages": [{'role': 'user', 'content': content}]}

        # Используем astream_events версии v2 для перехвата генерации модели внутри агента
        async for event in self.agent.astream_events(inputs, version="v2"):
            kind = event["event"]

            # Нам нужны чанки вызова чат-модели на финальном этапе формирования структурированного ответа
            if kind == "on_chat_model_stream":
                # Так как используется response_format (Pydantic), модель генерирует raw JSON строку.
                # Извлекаем сырые кусочки токенов.
                chunk_text = event["data"]["chunk"].content

                # Фильтруем служебные символы JSON разметки (кавычки, фигурные скобки),
                # чтобы TTS не пытался читать "знак двоеточия, открывающаяся кавычка"
                if chunk_text and chunk_text not in ['{', '}', '[', ']', ':', '"', ',']:
                    yield chunk_text

    # async def ask_and_speak(self, prompt: str, context_data: MyContext2) -> AkimaResponse:
    #     """
    #     Принимает запрос, выполняет агента, извлекает текст из структуры
    #     AkimaResponse (пропуская thought_emotion), озвучивает его и возвращает объект ответа.
    #     """
    #     print(f"[Akima] Обработка запроса: {prompt}")
    #
    #     inputs = {"messages": [HumanMessage(content=prompt)]}
    #
    #     # 1. Дожидаемся быстрого выполнения агента
    #     final_result = await self.agent.ainvoke(inputs, context=context_data)
    #
    #     # 2. Извлекаем структурированный ответ Pydantic из словаря LangGraph
    #     structured_response = final_result.get("structured_response")
    #
    #     if structured_response and hasattr(structured_response, "answer_parts"):
    #         # Собираем все текстовые реплики из массива answer_parts
    #         text_pieces = []
    #         for part in structured_response.answer_parts:
    #             # Извлекаем поле text (например, 'Связь есть, я слышу вас прекрасно...')
    #             if hasattr(part, "text") and part.text:
    #                 text_pieces.append(part.text)
    #
    #         # Соединяем реплики в один связный текст для озвучки
    #         full_text_to_speak = " ".join(text_pieces)
    #
    #         if full_text_to_speak.strip():
    #             print(f"[Akima TTS] Озвучиваю текст: {full_text_to_speak}")
    #
    #             # Создаем легковесный асинхронный генератор одного куска текста
    #             async def text_chunk_generator():
    #                 yield full_text_to_speak
    #
    #             # Передаем генератор в нашу функцию плавного проигрывания Fish Audio
    #             # Она отработает мгновенно без стартового треска благодаря встроенному буферу
    #             await play_llm_response_stream(text_chunk_generator())
    #     else:
    #         print("[Akima TTS] Предупреждение: Структурированный ответ пуст или имеет неверный формат.")
    #
    #     return structured_response

    async def debug_agent_stream(self, prompt: str):
        """
        Выводит в консоль все внутренние события агента для анализа структуры данных.
        """
        print(f"\n=== ЗАПУСК ДИАГНОСТИКИ ПОТОКА ДЛЯ ЗАПРОСА: '{prompt}' ===")
        data = {"platform": "desktop", 'is_owner': True,
                'datetime': datetime.datetime.now(ZN).isoformat()}
        content = [{'type': 'text', 'text': json.dumps(data) + ' ' + prompt}]
        inputs = {"messages": [{'role': 'user', 'content': content}]}

        async for event in self.agent.astream_events(inputs, version="v2"):
            kind = event["event"]
            name = event.get("name", "Unknown")

            # 1. Логируем чанки, которые приходят напрямую от Чат-Модели
            if kind == "on_chat_model_stream":
                chunk = event["data"]["chunk"]
                print(f"[{kind}] (от {name}) -> Сырой чанк: {repr(chunk.content)}")

                # Если модель передает дополнительную информацию (например, tool_calls)
                if chunk.additional_kwargs:
                    print(f"   └─ Доп. параметры: {chunk.additional_kwargs}")

            # 2. Логируем моменты, когда запускаются или завершаются цепочки/инструменты
            elif kind in ["on_chain_start", "on_chain_end"]:
                # Выводим только финальный результат цепочки, чтобы не спамить
                if kind == "on_chain_end" and name == "LangGraph":
                    print(f"\n[{kind}] Финальный выход цепочки: {event['data'].get('output')}")

            # 3. Логируем вызовы инструментов (если они сработали)
            elif kind == "on_tool_start":
                print(f"[{kind}] Агент вызвал инструмент: {name} с аргументами: {event['data'].get('input')}")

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
            "current_datetime": self.time_module.get_current_time_info().model_dump()

        }

    async def send_system_message(self, content):
        answer = await self.agent.ainvoke(
            {"messages": [{"role": "system", "content": f'[{json.dumps(self.generate_info_data())}] ' + content}]},
            config=self.config, timeout=120.0)
        if self.enable_native_client:
            structured = answer.get("structured_response")
            if structured is None:
                result = await self.agent.ainvoke({"messages": [
                    {"role": "system",
                     "content": f'Ты не вернула structured_response. Ответь СЕЙЧАС строго валидным AkimaResponse с answer_parts.'}]}
                )
                structured = result.get("structured_response")

            if structured is None:
                structured = AkimaResponse(
                    answer_parts=[AkimaAnswer(text="Не смогла сформировать ответ, повтори.", thought_emotion="")])
            return structured
        else:
            structured = answer["messages"][-1].content_blocks
            if len(structured) <= 0:
                result = await self.agent.ainvoke({"messages": [
                    {"role": "system", "content": f'Ты ничего не вернула!'}]}
                )
                structured = result["messages"][-1].content_blocks
            if structured is None or len(structured) <= 0:
                answer = "Не смогла сформировать ответ, повтори."
            else:
                answer = structured[-1]['text']
            return answer

    async def send_message(self, content):
        usage_callback = TokenUsageCallback()

        # Сохраняем настройки твоего конфига и добавляем callback.
        run_config = {
            **self.config,
            "callbacks": [
                *self.config.get("callbacks", []),
                usage_callback,
            ],
            "recursion_limit": self.recursion_limit,
        }
        # if not sub_agent:
        answer = await self.agent.ainvoke({"messages": content},
                                          config=run_config, timeout=120.0)
        # else:
        #     answer = await self.discord_sub_agent.ainvoke({"messages": content},
        #                                                   config=self.config, timeout=120.0)
        if self.enable_native_client:
            structured = answer.get("structured_response")
            if structured is None:
                result = await self.agent.ainvoke({"messages": [
                    {"role": "system",
                     "content": f'Ты не вернула structured_response. Ответь СЕЙЧАС строго валидным AkimaResponse с answer_parts.'}]}
                )
                structured = result.get("structured_response")

            if structured is None:
                structured = AkimaResponse(
                    answer_parts=[AkimaAnswer(text="Не смогла сформировать ответ, повтори.", thought_emotion="")])
            return structured
        else:
            structured = answer["messages"][-1].content_blocks
            if len(structured) <= 0:
                result = await self.agent.ainvoke(
                    {"messages": [{"role": "system", "content": "Ты ничего не вернула!"}]},
                    config=run_config,
                    timeout=120.0,
                )
                structured = result["messages"][-1].content_blocks
            if structured is None or len(structured) <= 0:
                answer = "Не смогла сформировать ответ, повтори."
            else:
                answer = structured[-1]['text']
            usage_callback.log_summary()
            return answer

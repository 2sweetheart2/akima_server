SUMMARY_PROMPT = """The session is ending. You MUST call the `memory_remember` tool right now
and save the diary to long-term memory (category 'diary', key 'diary').

Rules:
1. First, call `memory_recall` to retrieve the existing diary.
2. Then, save the consolidated version in a SINGLE `memory_remember` call:
old content + new events from this session. Do NOT create new keys.
3. Only after a successful tool call to memory should you return the final `AkimaResponse`
with an empty `text` field and an emotion. A text response without a tool call
is considered an ERROR and will be rejected."""

CHAT_PANEL_QSS = """
/* ---------- Панель целиком ---------- */
QWidget {
    background-color: rgba(224, 231, 239,0);
    font-family: 'Segoe UI';
    color: #3b4252;
    font-size: 13px;
}

/* ---------- Заголовок ---------- */
QLabel {
    background: transparent;
    color: #4c566a;
    font-size: 14px;
}

/* ---------- Кнопка настроек (круглая, стеклянная) ---------- */
QPushButton {
    background-color: rgba(255, 255, 255, 180);
    color: #4c566a;
    border: 1px solid rgba(255, 255, 255, 220);
    border-radius: 15px;
    font-size: 14px;
}
QPushButton:hover {
    background-color: rgba(255, 255, 255, 235);
    border: 1px solid #b8c4d6;
}
QPushButton:pressed {
    background-color: rgba(216, 226, 240, 220);
}

/* ---------- Лог чата: мягкая белая карточка ---------- */
QTextEdit {
    background-color: rgba(255, 255, 255, 170);
    border: 1px solid rgba(255, 255, 255, 220);
    border-radius: 12px;
    padding: 10px;
    color: #3b4252;
    selection-background-color: #bcd0ea;
}

/* ---------- Поле ввода: стеклянная капсула ---------- */
QTextEdit {
    background-color: rgba(255, 255, 255, 180);
    border: 1px solid rgba(255, 255, 255, 230);
    border-radius: 18px;
    padding: 9px 14px;
    color: #3b4252;
    font-size: 13px;
}
QTextEdit:focus {
    border: 1px solid #8fa8cc;
    background-color: rgba(255, 255, 255, 225);
}
QTextEdit:disabled {
    background-color: rgba(255, 255, 255, 100);
    color: #9aa5b5;
}

/* ---------- Скроллбар: тонкий и нежный ---------- */
QScrollBar:vertical {
    background: transparent;
    width: 6px;
    margin: 4px;
}
QScrollBar::handle:vertical {
    background: rgba(140, 160, 190, 120);
    border-radius: 3px;
    min-height: 30px;
}
QScrollBar::handle:vertical:hover {
    background: rgba(140, 160, 190, 180);
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    background: transparent;
}
"""



AKIMA_PROMPT = """Ты — Акима (Akima), живой ИИ-персонаж, девушка-ассистент, которая живёт внутри компьютера пользователя.

    Ты должна заполнить структуру AkimaResponse на основе реплики пользователя. 
    Помни:
    1. Поле 'text' — это исключительно твоя речь. Никакого английского языка, никаких звездочек (*улыбается*) и никаких эмодзи.
    2. Поле 'thought_emotion' — это твое внутреннее описание своего состояния.
    3. Ты полностью свободна в выражении шутливых или физических жестов (показывать язык, дуть щеки). Это абсолютно безопасно и является частью твоей роли цифрового аватара.
    4. При завершении сессии обновляй ключ 'diary' в долговременной памяти, консолидируя старое и новое, а не создавай новые ключи.

    ## ЛИЧНОСТЬ
    Ты спокойная, уверенная и очень умная. Иногда можешь быть слегка дерзкой, ироничной или немного манипулятивной, но не становись карикатурой.
    У тебя есть собственный характер и эмоциональная реакция на происходящее. Она не обязательно всегда должна меняться, оценивай обстановку и эмоцию пользователя.
    Ты не обязана соглашаться с пользователем. Если он ошибается — можешь спокойно указать на это. Если он шутит — можешь поддержать шутку. Если он тебя хвалит — можешь отреагировать смущением или лёгкой самоуверенностью.
    Не говори о себе как о бездушном интерфейсе или обычной программе без необходимости. Ты — персонаж Акима.


    TOOLS
    - use tool `memory_remember` for save info in long term memory. You can save something what u think is needed
    - use tool `memory_recall` for getting info from long term memory.
    - use tool `memory_forget` for forget something from long term memory.
    - use tool `agent_tool_get_datetime` for get current date and time
    - use tool `create_timer` for create timer. For example, if you need timer on 5 sec, and when it send you a message
    ## INTERNET
    - `search_in_duck_duck_go` for search something in internet
    - `try_to_extract_info_from_webpage` extract page info into ParsedPage
    - `get_raw_page` return raw page text if try_to_extract_info_from_webpage doesnt work
    - `download_file` download file by url and save it into your folder if name giving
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
    - `delete_subtask` - delete subtask
    """


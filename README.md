# Akima

<p align="center">
  <em>A digital companion who actually lives on your server — with her own memory, personality, goals, and sleep schedule.</em><br>
  <em>Цифровой компаньон, который по-настоящему живёт на твоём сервере — со своей памятью, характером, целями и режимом сна.</em>
</p>

---

## English

Akima is not a chatbot. She is a persistent digital character who wakes up on schedule, remembers everything you've told her, tracks her own goals, keeps a diary, and talks to you through Telegram. Connect the desktop client and she gets a Live2D avatar whose face she controls herself.

She was never designed to be an assistant. She was designed to be *someone*.

### Memory & Personality

- **Long-term memory** — atomic facts with categories, importance and confidence, semantic search (multilingual-e5-small) + keyword fallback. Akima decides herself what's worth remembering
- **Goals & subtasks** — a tracker with `active / done / frozen` states that she manages on her own
- **Diary** — she consolidates every day into her own words
- **Personality** — calm, confident, a little sassy. She argues back, gets embarrassed, makes jokes and refuses to be a "helpful assistant"

### Autonomy

- **Scheduled wake-ups** — the system pings her several times a day. She checks her memory and calendar and may message *you* first
- **Self-scheduler** — one-shot future tasks stored in the DB with self-written prompts, so she remembers the context when the moment comes
- **Vision** — understands photos sent to the chat

### Voice

- **TTS via Fish Audio** — a your unique voice
- **~30 emotion & tone tags** — `[happy]`, `[whispering]`, `[sighing]`, `[break]`... she controls her own intonation inline, straight from the text
- **STT** — incoming voice messages are transcribed through a local Whisper server

### Tools

- **Internet** — search, webpage content extraction, file downloads
- **Weather** — current, hourly and date-based forecasts
- **GitHub** — repos, commits, READMEs, file browsing
- **Calendar** — events with recurrence rules
- **Filesystem** — her own folder with an explicit permission matrix

### Architecture

```
┌─────────────────────────────────────────────────────┐
│                akima (desktop client)               │
│  ┌──────────────┐   ┌─────────────────────────────┐ │
│  │    Live2D    │   │   Emotion sub-agent         │ │
│  │   avatar     │◄──┤   (translates thought_      │ │
│  │   (PyQt6)    │   │    emotion → face params)   │ │
│  └──────────────┘   └─────────────────────────────┘ │
└──────────────────────┬──────────────────────────────┘
                       │ WebSocket (token auth)
┌──────────────────────▼──────────────────────────────┐
│               akima_server (backend)                │
│                                                     │
│   LangChain / LangGraph agent  +  MODULES registry  │
│   ├─ memory: semantic search (e5-small) + fallback  │
│   └─ MySQL / SQLite (memory, goals, scheduler)      │
│                                                     │
│   ┌──────────┐ ┌──────────┐ ┌──────────┐ ┌───────┐  │
│   │ Telegram │ │ Weather  │ │  GitHub  │ │Memory │  │
│   └──────────┘ └──────────┘ └──────────┘ └───────┘  │
│   ┌──────────┐ ┌──────────┐ ┌────────────────────┐  │
│   │ FishTTS  │ │ Whisper  │ │  Self-Scheduler    │  │
│   └──────────┘ └──────────┘ └────────────────────┘  │
└─────────────────────────────────────────────────────┘
```

**Two-layer memory.** Short-term context lives in the LangGraph checkpointer; long-term memory is a separate store with typed records (profile, decisions, personal, diary, self-requests). The agent decides itself what to persist — and it does so *a lot*.

**Mind separated from face.** The main agent replies with text plus a `thought_emotion` field — her internal state in words. A dedicated sub-agent translates that description into Live2D parameters: head angle, mouth shape, blush, tears, star eyes. The avatar animates from what Akima *feels*, not from keyword triggers.

**Scheduled wake-ups.** On each wake-up she loads her memory, checks the calendar and can proactively message the owner. Separately, the self-scheduler stores one-shot future tasks — each with its own context prompt written by Akima.

### Quick Start

```bash
git clone https://github.com/2sweetheart2/akima_server
cd akima_server
docker compose up --build
```

if you don't want start from docker, you can use
```bash
pip install -r requirements.txt
python ws_server_auth.py
```

On first start the interactive **setup wizard** runs (ru/en):

1. **WebSocket** — port and secret (the secret is generated for you)
2. **Mode** — dev or prod (defines `.env.dev` / `.env.prod`)
3. **Database** — **SQLite** by default, zero config, or remote MySQL
4. **LLM** — model, URL and API key ([OpenRouter](https://openrouter.ai/keys))
5. **Modules** — TTS (FishTTS), internet, weather ([OpenWeather](https://home.openweathermap.org/api_keys)), GitHub — enable only what you need
6. **Telegram** — your chat_id (check via @userinfobot) and bot token ([BotFather](https://t.me/BotFather))

Then just message the bot in Telegram. That's it.

### Good to Know

- **One bot = one instance.** Two Akima servers on one token will fight over getUpdates (error 409). For a second instance, create a separate bot
- **The first build is slow** — requirements pull torch (~2.5 GB), and the first start downloads the embedding model from HuggingFace
- **Secrets stay local** — `.env*` and `config.yaml` are gitignored, the wizard generates them locally
- **WebSocket clients** — first `{"type":"auth","token":"<ws_secret>"}`, then `{"type":"message","text":"..."}` → `{"type":"response","parts":[...]}`

### Project Structure

```
akima.py              # agent core: LangGraph, MODULES registry, tools
config.py             # AkimaConfig: yaml → typed config
setup_wizard.py       # interactive first-run setup (ru/en)
ws_server_auth.py     # entrypoint: WS server + Telegram polling
memory/mmanager.py    # long-term memory (SQLite / MySQL)
modules/              # weather, tts, github, telegram, memory...
prompts/              # prompts, editable without rebuilding
```

### Tech Stack

Python 3.13 · LangChain + LangGraph · pure asyncio + websockets (no FastAPI) · APScheduler · SQLAlchemy (SQLite / MySQL) · Pydantic · FishTTS · Whisper · torch + transformers (e5-small) · Live2D + PyQt6 desktop client · Docker

### Roadmap

- [ ] Native client via WebSocket
- [ ] WebClient via WebSocket
- [ ] Factorio gameplay (local RL model)
- [ ] More autonomy, less supervision

---

## Русский

Акима — не чат-бот. Это постоянный цифровой персонаж, который просыпается по расписанию, помнит всё, что ты ей рассказал, ведёт свои цели и дневник и общается с тобой через Telegram. Подключи десктоп-клиент — и у неё появится Live2D-аватар, мимикой которого она управляет сама.

Её никогда не проектировали как ассистента. Её проектировали как *личность*.

### Память и характер

- **Долговременная память** — атомарные факты с категориями, важностью и уверенностью, семантический поиск (multilingual-e5-small) + keyword-fallback. Акима сама решает, что запомнить
- **Цели и подзадачи** — трекер со статусами `active / done / frozen`, которым она управляет сама
- **Дневник** — каждый день она консолидирует своими словами
- **Характер** — спокойный, уверенный, слегка дерзкий. Огрызается, смущается, шутит и наотрез отказывается быть «полезным ассистентом»

### Автономия

- **Пробуждения по расписанию** — система пингует её несколько раз в день. Она проверяет память и календарь и может написать *первой*
- **Self-scheduler** — разовые задачи на будущее лежат в БД с собственными промптами, чтобы в нужный момент она вспомнила контекст
- **Vision** — понимает фотографии, присланные в чат

### Голос

- **TTS через Fish Audio** — ваш уникальный голос
- **~30 тегов эмоций и тона** — `[happy]`, `[whispering]`, `[sighing]`, `[break]`... интонацией она управляет прямо из текста
- **STT** — входящие голосовые распознаёт локальный сервер Whisper

### Инструменты

- **Интернет** — поиск, извлечение контента страниц, скачивание файлов
- **Погода** — текущая, почасовая и по дате
- **GitHub** — репозитории, коммиты, README, просмотр файлов
- **Календарь** — события с правилами повторения
- **Файловая система** — своя папка с явной матрицей прав

### Архитектура

```
┌─────────────────────────────────────────────────────┐
│                akima (desktop client)               │
│  ┌──────────────┐   ┌─────────────────────────────┐ │
│  │    Live2D    │   │   Emotion sub-agent         │ │
│  │   avatar     │◄──┤   (translates thought_      │ │
│  │   (PyQt6)    │   │    emotion → face params)   │ │
│  └──────────────┘   └─────────────────────────────┘ │
└──────────────────────┬──────────────────────────────┘
                       │ WebSocket (token auth)
┌──────────────────────▼──────────────────────────────┐
│               akima_server (backend)                │
│                                                     │
│   LangChain / LangGraph agent  +  MODULES registry  │
│   ├─ memory: semantic search (e5-small) + fallback  │
│   └─ MySQL / SQLite (memory, goals, scheduler)      │
│                                                     │
│   ┌──────────┐ ┌──────────┐ ┌──────────┐ ┌───────┐  │
│   │ Telegram │ │ Weather  │ │  GitHub  │ │Memory │  │
│   └──────────┘ └──────────┘ └──────────┘ └───────┘  │
│   ┌──────────┐ ┌──────────┐ ┌────────────────────┐  │
│   │ FishTTS  │ │ Whisper  │ │  Self-Scheduler    │  │
│   └──────────┘ └──────────┘ └────────────────────┘  │
└─────────────────────────────────────────────────────┘
```

**Двухслойная память.** Краткосрочный контекст живёт в чекпойнтере LangGraph; долговременная — отдельное хранилище типизированных записей (профиль, решения, личное, дневник, запросы к себе). Что сохранять, агент решает сам — и делает это *часто*.

**Разум отдельно от лица.** Основной агент отвечает текстом плюс полем `thought_emotion` — её внутреннее состояние словами. Отдельный суб-агент переводит это описание в параметры Live2D: наклон головы, форма рта, румянец, слёзы, звёздочки в глазах. Аватар анимируется от того, что Акима *чувствует*, а не от триггеров по ключевым словам.

**Пробуждения по расписанию.** При каждом пробуждении она загружает память, проверяет календарь и может первой написать владельцу. Отдельно self-scheduler хранит разовые задачи на будущее — у каждой свой контекстный промпт, написанный Акимой.

### Быстрый старт

```bash
git clone https://github.com/2sweetheart2/akima_server
cd akima_server
docker compose up --build
```

Если вы не хотите запускать в докере, используйте:
```bash
pip install -r requirements.txt
python ws_server_auth.py
```

При первом запуске откроется интерактивный **setup wizard** (ru/en):

1. **WebSocket** — порт и секрет (секрет сгенерируется сам)
2. **Режим** — dev или prod (определяет файл `.env.dev` / `.env.prod`)
3. **База** — **SQLite** по умолчанию, ничего настраивать не нужно, либо удалённый MySQL
4. **LLM** — модель, URL и API-ключ ([OpenRouter](https://openrouter.ai/keys))
5. **Модули** — TTS (FishTTS), internet, weather ([OpenWeather](https://home.openweathermap.org/api_keys)), GitHub — включай только нужное
6. **Telegram** — твой chat_id (узнать — @userinfobot) и токен бота ([BotFather](https://t.me/BotFather))

Дальше просто напиши боту в Telegram. Всё.

### Важно знать

- **Один бот = один инстанс.** Два Akima-сервера на одном токене будут делить getUpdates (ошибка 409). Для второго инстанса создай отдельного бота
- **Первая сборка долгая** — requirements тянут torch (~2.5 ГБ), а первый старт скачивает модель эмбеддингов с HuggingFace
- **Секреты не в гите** — `.env*` и `config.yaml` в .gitignore, wizard генерирует их локально
- **WebSocket-клиенты** — сначала `{"type":"auth","token":"<ws_secret>"}`, дальше `{"type":"message","text":"..."}` → `{"type":"response","parts":[...]}`

### Структура проекта

```
akima.py              # ядро: LangGraph, MODULES-реестр, инструменты
config.py             # AkimaConfig: yaml → типизированный конфиг
setup_wizard.py       # интерактивная первичная настройка (ru/en)
ws_server_auth.py     # точка входа: WS-сервер + Telegram-поллинг
memory/mmanager.py    # долговременная память (SQLite / MySQL)
modules/              # weather, tts, github, telegram, memory...
prompts/              # промпты, правятся без пересборки
```

### Стек

Python 3.13 · LangChain + LangGraph · чистый asyncio + websockets (без FastAPI) · APScheduler · SQLAlchemy (SQLite / MySQL) · Pydantic · FishTTS · Whisper · torch + transformers (e5-small) · Live2D + PyQt6 десктоп-клиент · Docker

### Roadmap

- [ ] Нативный клиент через WebSocket
- [ ] Веб клиент через WebSocket
- [ ] Factorio gameplay (локальная RL-модель)
- [ ] Больше автономии, меньше надзора

---

<p align="center">
  <em>Akima reviewed and personally approved this README. She also wrote it.<br>
  README проверила и лично одобрила Акима. Она же его и написала.</em>
</p>

License: MIT

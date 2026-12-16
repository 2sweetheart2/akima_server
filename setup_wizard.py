import os, sys, secrets
import yaml

LINE = "=" * 46

TEXTS = {
    "ru": {
        "choose": "Выбери язык интерфейса (ru/en)",
        "banner_sub": "настройка .env + config.yaml",
        "exists": "config.yaml уже существует — запускай с --edit",
        "done": "Готово! Перезапусти программу для применения изменений.",
        "sec_websocket": "Websocket",
        "sec_sql": "База данных",
        "sec_llm": "LLM",
        "sec_tts": "Голос (TTS)",
        "sec_modules": "Модули",
        "sec_telegram": "Telegram",
        "ws_setup": "Настроить websocket вручную?",
        "ws_port": "Порт websocket",
        "ws_ip": "IP для websocket (Enter = 0.0.0.0)",
        "ws_secret": "Ключ websocket (Enter = сгенерировать)",
        "ws_gen": "ключ сгенерирован и записан",
        "use_sqlite": "SQLite (y) или MySQL (n)?",
        "mysql_setup": "Настроить удалённый MySQL?",
        "mysql_host": "Хост MySQL",
        "mysql_port": "Порт MySQL",
        "mysql_user": "Пользователь MySQL",
        "mysql_pass": "Пароль MySQL",
        "llm_model": "Имя модели",
        "llm_url": "URL API",
        "llm_recursion": "Recursion limit (15-20 если цикл, 150 по умолчанию)",
        "llm_key": "API ключ LLM",
        "tts_model": "Модель TTS",
        "tts_ref": "reference_id для FishTTS",
        "fish_key": "Fish API ключ",
        "weather_key": "OpenWeather API ключ",
        "github_user": "GitHub username",
        "github_token": "GitHub токен",
        "tg_owner": "Твой telegram ID (owner)",
        "bot_token": "Telegram bot token",
        "enable_m": "Включить {}? (y/n)",
        "timezone": "Часовой пояс (Enter = Europe/Moscow)",
        "dev_mode": "Режим разработки (dev=true)? (y/n)",
        "saved": "записано",
        "sec_taken": "принято, {} символов",
        "sec_empty": "пустой ввод",
        "sec_skip": "пропускаю — впиши руками в .env",
        "missing_warn": "ВНИМАНИЕ, пустые критичные ключи: {}",
        "missing_hint": "впиши их руками в {} перед запуском сервера",
    },
    "en": {
        "choose": "Choose interface language (ru/en)",
        "banner_sub": "setup .env + config.yaml",
        "exists": "config.yaml already exists — run with --edit",
        "done": "Done! Restart the program to apply changes.",
        "sec_websocket": "Websocket",
        "sec_sql": "Database",
        "sec_llm": "LLM",
        "sec_tts": "Voice (TTS)",
        "sec_modules": "Modules",
        "sec_telegram": "Telegram",
        "ws_setup": "Configure websocket manually?",
        "ws_port": "Websocket port",
        "ws_ip": "Websocket IP (Enter = 0.0.0.0)",
        "ws_secret": "Websocket secret (Enter = generate new)",
        "ws_gen": "secret generated and saved",
        "use_sqlite": "SQLite (y) or MySQL (n)?",
        "mysql_setup": "Configure remote MySQL?",
        "mysql_host": "MySQL host",
        "mysql_port": "MySQL port",
        "mysql_user": "MySQL user",
        "mysql_pass": "MySQL password",
        "llm_model": "Model name",
        "llm_url": "API URL",
        "llm_recursion": "Recursion limit (15-20 if cycles, default 150)",
        "llm_key": "LLM API key",
        "tts_model": "TTS model",
        "tts_ref": "FishTTS reference_id",
        "fish_key": "Fish API key",
        "weather_key": "OpenWeather API key",
        "github_user": "GitHub username",
        "github_token": "GitHub token",
        "tg_owner": "Your telegram ID (owner)",
        "bot_token": "Telegram bot token",
        "enable_m": "Enable {}? (y/n)",
        "timezone": "Timezone (Enter = Europe/Moscow)",
        "dev_mode": "Development mode (dev=true)? (y/n)",
        "saved": "saved",
        "sec_taken": "accepted, {} characters",
        "sec_empty": "empty input",
        "sec_skip": "skipped — fill it manually in .env",
        "missing_warn": "WARNING, critical keys are empty: {}",
        "missing_hint": "fill them manually in {} before starting the server",
    },
}


def banner(t):
    print(f"""
{LINE}
            AKIMA SETUP WIZARD
{LINE}
   {t["banner_sub"]}
""")


def step(n, total, text):
    print(f"\n[{n}/{total}] {text}\n" + "-" * 30)


def ok(t, text):
    print(f"  [ok]   {text}")


def warn(t, text):
    print(f"  [!!]   {text}")


def ask(prompt, default=None):
    hint = f" [{default}]" if default else ""
    val = input(f"  > {prompt}{hint}: ").strip()
    return val or default


def ask_bool(prompt):
    return input(f"  > {prompt} [y/n]: ").strip().lower() in ("y", "yes", "д", "да")


def ask_int(prompt, default):
    val = ask(prompt, str(default))
    try:
        return int(val)
    except ValueError:
        return default


def _read_hidden(prompt: str) -> str:
    """Скрытый ввод со звёздочками. Windows - msvcrt, остальное - getpass. Fallback - видимый ввод."""
    sys.stdout.write(f"  > {prompt}: ")
    sys.stdout.flush()
    if os.name == "nt":
        try:
            import msvcrt
            chars = []
            while True:
                ch = msvcrt.getwch()
                if ch in ("\r", "\n"):
                    break
                if ch in ("\x08", "\x7f"):
                    if chars:
                        chars.pop()
                        sys.stdout.write("\b \b")
                        sys.stdout.flush()
                    continue
                if ch == "\x03":  # Ctrl+C
                    raise KeyboardInterrupt
                chars.append(ch)
                sys.stdout.write("*")
                sys.stdout.flush()
            sys.stdout.write("\n")
            return "".join(chars).strip()
        except Exception:
            pass
    else:
        try:
            import getpass
            val = getpass.getpass("")
            return val.strip()
        except Exception:
            pass
    return input("(видимый ввод): ").strip()


def ask_secret(prompt: str, t: dict, retries: int = 1) -> str:
    """Скрытый ввод со звёздочками и подтверждением. Пустой ввод переспрашивается."""
    for _ in range(retries + 1):
        val = _read_hidden(prompt)
        if val:
            print(f"     [ok]   {t['sec_taken'].format(len(val))}")
            return val
        print(f"     [!!]   {t['sec_empty']}")
    print(f"     [!!]   {t['sec_skip']}")
    return ""


def create_config(edit=False):
    lang = ""
    while lang not in ("ru", "en"):
        lang = ask(TEXTS["ru"]["choose"]).lower()
    t = TEXTS[lang]

    banner(t)
    if os.path.exists("config.yaml") and not edit:
        warn(t, t["exists"])
        sys.exit(0)

    env = {}
    config = {}

    # --- websocket ---
    step(1, 6, t["sec_websocket"])
    if ask_bool(t["ws_setup"]):
        config["websocket"] = {
            "port": ask_int(t["ws_port"], 22467),
            "ip": ask(t["ws_ip"], "0.0.0.0"),
        }
        secret = ask(t["ws_secret"], "")
        if secret:
            env["ws_secret"] = secret
        else:
            env["ws_secret"] = secrets.token_urlsafe(32)
            ok(t, t["ws_gen"])
    else:
        config["websocket"] = {"port": 22467, "ip": "0.0.0.0"}
        env["ws_secret"] = secrets.token_urlsafe(32)
        ok(t, t["ws_gen"])

    # --- dev: от него зависит имя env-файла ---
    dev_mode = ask_bool(t["dev_mode"])
    config["dev"] = dev_mode

    # --- sql ---
    step(2, 6, t["sec_sql"])
    if ask_bool(t["use_sqlite"]):
        config["sql"] = {"mysql_lite": True, "dev": True}
    elif ask_bool(t["mysql_setup"]):
        config["sql"] = {
            "mysql_lite": False,
            "dev": False,
            "remote_mysql": ask(t["mysql_host"]),
            "remote_db_port": ask_int(t["mysql_port"], 3306),
            "remote_db_user": ask(t["mysql_user"], "root"),
        }
        env["db_psw"] = ask_secret(t["mysql_pass"], t)
    else:
        config["sql"] = {
            "mysql_lite": False,
            "dev": False,
            "remote_mysql": "localhost",
            "remote_db_port": 3306,
            "remote_db_user": "root",
        }

    # --- llm ---
    step(3, 6, t["sec_llm"])
    config["llm"] = {
        "model_name": ask(t["llm_model"], "z-ai/glm-5.3-flash"),
        "recursion_limit": ask_int(t["llm_recursion"], 150),
        "api_url": ask(t["llm_url"], "https://openrouter.ai/api/v1"),
    }
    env["api_key"] = ask_secret(t["llm_key"], t)

    # --- tts: секция всегда, enable флаг ---
    step(4, 6, t["sec_tts"])
    tts_on = ask_bool(t["enable_m"].format("TTS"))
    config["tts"] = {
        "enable": tts_on,
        "model": ask(t["tts_model"], "s2.1-pro-free") if tts_on else "s2.1-pro-free",
        "reference_id": ask(t["tts_ref"]) if tts_on else "",
    }
    if tts_on:
        env["fish_api_key"] = ask_secret(t["fish_key"], t)

    # --- modules: секции всегда существуют, меняется только enable ---
    step(5, 6, t["sec_modules"])
    config["internet"] = {"enable": ask_bool(t["enable_m"].format("internet"))}

    weather_on = ask_bool(t["enable_m"].format("weather"))
    config["weather"] = {"enable": weather_on}
    if weather_on:
        env["open_weather_key"] = ask_secret(t["weather_key"], t)

    gh_on = ask_bool(t["enable_m"].format("github"))
    config["github"] = {
        "enable": gh_on,
        "username": ask(t["github_user"]) if gh_on else "",
    }
    if gh_on:
        env["github_token"] = ask_secret(t["github_token"], t)

    # --- telegram ---
    step(6, 6, t["sec_telegram"])
    owner = ask(t["tg_owner"])
    config["telegram"] = {"enable": True, "telegram_owner_id": owner}
    env["telegram_bot_token"] = ask_secret(t["bot_token"], t)

    config["timezone"] = ask(t["timezone"], "Europe/Moscow")

    # --- единая структура .env: все ключи всегда, пустые если не выбраны ---
    for k in ("ws_secret", "db_psw", "api_key", "fish_api_key",
              "open_weather_key", "github_token", "telegram_bot_token"):
        env.setdefault(k, "")

    # --- write: .env.prod если dev=False, иначе .env.dev ---
    env_filename = ".env.prod" if not dev_mode else ".env.dev"
    with open(env_filename, "w") as f:
        for k, v in env.items():
            f.write(f"{k}={v}\n")
    with open("config.yaml", "w") as f:
        yaml.safe_dump(config, f, allow_unicode=True, sort_keys=False)

    ok(t, env_filename)
    ok(t, "config.yaml")

    # --- финальная сводка: что заполнено, что пусто (значения не показываем) ---
    print(f"\n{LINE}\n  .env:")
    for k, v in env.items():
        status = f"заполнен ({len(v)} симв.)" if v else "ПУСТО"
        print(f"    {k:<20} {status}")

    missing = [k for k in ("api_key", "telegram_bot_token") if not env.get(k)]
    if missing:
        print(f"\n  [!!] {t['missing_warn'].format(', '.join(missing))}")
        print(f"  [!!] {t['missing_hint'].format(env_filename)}")

    print(f"\n{LINE}\n{t['done']}\n{LINE}")


if __name__ == "__main__":
    create_config()

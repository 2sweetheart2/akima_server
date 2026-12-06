class AkimaConfig:
    # Identity
    akima_name: str = "Akima"
    user_name: str | None = None  # появится в промпте
    owner_chat_id: str  # замена хардкода

    # Feature flags (перенос enable_*)
    enable_telegram: bool = True
    enable_tts: bool = True
    enable_sst: bool = False
    enable_github: bool = True
    enable_weather: bool = True
    enable_internet: bool = True
    enable_calendar: bool = True
    enable_native_client: bool = False
    enable_discord: bool = False

    default_timezone: str

    telegram_bot_token: str

    # FishTTS
    fish_api_key: str  # из .env
    fish_reference_id: str  # ГОЛОС! сейчас захардкожен в akima.py
    fish_model: str = "s2.1-pro-free"

    # Модель
    model_name: str = "z-ai/glm-5.3-flash"  # сейчас вшит в akima.py
    max_tokens: int = 32768
    recursion_limit: int = 150
    api_url: str
    api_key: str

    db_ip: str
    db_port: int
    db_psw: str
    db_user: str
    local_db: bool = False

    github_token: str
    github_username: str

    open_weather_city: str
    open_weather_key: str

    # Кроссплатформа
    data_folder: str = "data"
    dev: bool = False

    ws_secret: str
    ws_port: int
    ws_ip: str

    @classmethod
    def load_from_yaml(cls, yaml: dict, dev=False):
        ws = yaml['websocket']
        sql = yaml['sql']
        llm = yaml['llm']
        tts = yaml['tts']
        github = yaml['github']
        weather = yaml['weather']
        telegram = yaml['telegram']
        internet = yaml['internet']

        instance = cls()
        instance.dev = dev
        instance.default_timezone = yaml['timezone']

        instance.db_ip = sql['remote_mysql']
        instance.db_port = sql['remote_db_port']
        instance.db_user = sql['remote_db_user']
        instance.db_psw = sql['remote_db_psw']
        instance.local_db = sql['mysql_lite']

        instance.model_name = llm['model_name']
        instance.recursion_limit = llm['recursion_limit']
        instance.api_url = llm['api_url']
        instance.api_key = llm['api_key']

        instance.owner_chat_id = telegram['telegram_owner_id']
        instance.enable_telegram = telegram['enable']
        instance.telegram_bot_token = telegram['bot_token']

        instance.enable_tts = tts['enable']
        instance.fish_api_key = tts['fish_key']
        instance.fish_model = tts['model']
        instance.fish_reference_id = tts['reference_id']

        instance.enable_github = github['enable']
        instance.github_token = github['token']
        instance.github_username = github['username']

        instance.enable_weather = weather['enable']
        instance.open_weather_key = weather['open_weather_key']

        instance.ws_secret = ws['secret']
        instance.ws_ip = ws['ip']
        instance.ws_port = ws['port']

        instance.enable_internet = internet['enable']

        return instance

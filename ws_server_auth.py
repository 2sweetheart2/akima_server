"""
WebSocket-сервер Акимы с авторизацией по токену.

Протокол:
  1) Клиент подключается и ПЕРВЫМ сообщением шлёт:
         {"type": "auth", "token": "<64 hex символов>"}
  2) Сервер проверяет токен по AUTH_TOKEN (или файлу tokens.json).
     Успех:   {"type": "auth_ok", ...}
     Ошибка:  {"type": "error", "error": "auth failed"} + закрытие соединения.
  3) Далее обычный обмен: {"type": "message", "text": ...} -> {"type": "response", ...}

Запуск: python ws_server_auth.py [--port 8765]
"""

import asyncio
import json
import os
import secrets
import sys
import time
import traceback

import websockets
import yaml
from dotenv import load_dotenv

from akima import Akima
from config import AkimaConfig
from http_panel.panel import process_request, set_auth_token
from setup_wizard import create_config
from utils.idk import log, json_serializer

AUTH_TIMEOUT = 10  # секунд на авторизацию после подключения
AUTH_TOKEN = None


def now() -> float:
    return time.time()


def build_response(text: str, emotion: str = "neutral") -> str:
    return json.dumps(
        {"type": "response", "text": f"Сервер получил: {text}", "emotion": emotion, "ts": now()},
        ensure_ascii=False,
    )


clients: set = set()


async def authenticate(ws) -> bool:
    """Ждём первое сообщение с токеном. Возвращает True, если авторизация пройдена."""
    try:
        raw = await asyncio.wait_for(ws.recv(), timeout=AUTH_TIMEOUT)
    except asyncio.TimeoutError:
        await ws.send(json.dumps({"type": "error", "error": "auth timeout"}, ensure_ascii=False))
        return False

    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return False

    token = data.get("token", "") if data.get("type") == "auth" else ""
    if not secrets.compare_digest(token, AUTH_TOKEN):
        await ws.send(json.dumps({"type": "error", "error": "auth failed"}, ensure_ascii=False))
        return False

    await ws.send(json.dumps({"type": "auth_ok", "ts": now()}, ensure_ascii=False))
    return True


async def handler(akima: Akima, ws):
    peer = ws.remote_address
    log.info("Подключение: %s", peer)

    # --- авторизация ---
    if not AUTH_TOKEN:
        log.error("WS_SECRET не задан, сервер не примет клиентов")
        await ws.close(code=4001, reason="server misconfigured")
        return

    try:
        raw = await asyncio.wait_for(ws.recv(), timeout=10)
        data = json.loads(raw)
    except asyncio.TimeoutError:
        await ws.close(code=4001, reason="auth timeout")
        return
    except json.JSONDecodeError:
        await ws.close(code=4001, reason="bad json")
        return

    token = data.get("token", "") if data.get("type") == "auth" else ""
    if not secrets.compare_digest(token, AUTH_TOKEN):
        await ws.send(json.dumps({"type": "error", "error": "auth failed"}, ensure_ascii=False))
        await ws.close(code=4001, reason="auth failed")
        return

    await ws.send(json.dumps({"type": "auth_ok"}, ensure_ascii=False))
    log.info("Клиент авторизован: %s", peer)
    clients.add(ws)

    snapshot = akima.memory_manager.get_cost_snapshot(100)
    t = json.dumps(snapshot, default=json_serializer, ensure_ascii=False)
    await ws.send(t)
    try:
        async for raw in ws:
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                await ws.send(json.dumps({"type": "error", "error": "bad json"}, ensure_ascii=False))
                continue

            msg_type = data.get("type")
            if msg_type == "ping":
                await ws.send(json.dumps({"type": "pong"}, ensure_ascii=False))
            elif msg_type == "message":
                text = data.get("text", "")
                log.info("Сообщение от клиента: %s", text)
                try:

                    answers = None
                    last_error = None

                    for attempt in range(3):  # 1 попытка + 2 ретрая
                        try:
                            result = await akima.send_message(text)
                            structured = result.get("structured_response")

                            if structured is None:
                                log.info(f"[send_message] structured_response is None, retry {attempt + 1}/3")
                                result = await akima.send_system_message(
                                    "Ты не вернула structured_response. Ответь СЕЙЧАС строго "
                                    "валидным AkimaResponse с answer_parts (text + thought_emotion). "
                                    "Никаких tool-call, только финальный ответ."
                                )
                                structured = result.get("structured_response")

                            if structured is not None:
                                answers = structured.answer_parts
                                break

                        except Exception as e:
                            last_error = e
                            log.warning(f"[send_message] attempt {attempt + 1} failed: {e!r}")

                    if not answers:
                        if last_error:
                            raise last_error
                        raise RuntimeError("structured_response is None после 3 попыток")
                    parts = [p.model_dump(mode="json") for p in answers]
                    reply = {'type': 'response', 'parts': parts}
                except Exception:
                    traceback.print_exc()
                    reply = {"type": "error", "error": "internal agent error"}
                await ws.send(json.dumps(reply, ensure_ascii=False))
            else:
                await ws.send(json.dumps({"type": "error", "error": f"unknown type: {msg_type}"}, ensure_ascii=False))
    except websockets.ConnectionClosed as e:
        log.info("Клиент отключился (%s)", e.code)
    finally:
        clients.discard(ws)


async def main(config: AkimaConfig):
    if not config.api_key or not config.api_url:
        raise SystemExit("Задай AKIMA_API_KEY и AKIMA_API_URL")
    akima = Akima(config)
    # akima = None

    if akima.telegram is not None:
        log.info(f'Telegram messages started! Only from {akima.telegram_owner_id}')
        akima.telegram.start_polling_async(
            akima.on_telegram_message, allowed_ids=[int(akima.telegram_owner_id)]
        )

    log.info("Инициализация агента...")
    init_text = await akima.init()
    log.info(f'Init text: {init_text}')
    log.info("Агент готов")

    async def handler_with_akima(ws):
        await handler(akima, ws)

    set_auth_token(AUTH_TOKEN)
    async with websockets.serve(handler_with_akima, config.ws_ip, config.ws_port, process_request=process_request):
        log.info(f"WebSocket-сервер Акимы слушает ws://{config.ws_ip}:{config.ws_port}")
        await asyncio.Future()


env_keys = ['ws_secret', 'db_psw', 'api_key', 'fish_api_key',
            'open_weather_key', 'github_token', 'telegram_bot_token']

if __name__ == "__main__":
    args = sys.argv[1:]

    if not os.path.exists('config.yaml') or '--edit' in args:
        create_config('--edit' in args)
        log.info("Restart program for apply changes.")
        exit()
    with open('config.yaml', 'r') as f:
        data = yaml.load(f, Loader=yaml.SafeLoader)
    if not isinstance(data, dict):
        raise Exception("config is bad!")
    config = AkimaConfig.load_from_yaml(data)
    load_dotenv(".env.prod" if config.dev is False else ".env.dev")  # usage only for change some tokens
    for key in env_keys:
        config.__setattr__(key, os.getenv(key))
    AUTH_TOKEN = config.ws_secret
    try:
        asyncio.run(main(config))
    except KeyboardInterrupt:
        log.info("Остановка сервера")

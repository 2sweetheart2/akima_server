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
import time
import traceback
from http_panel.panel import process_request, set_auth_token
import websockets
from dotenv import load_dotenv

from akima import Akima
from utils.idk import log, json_serializer

AUTH_TIMEOUT = 10  # секунд на авторизацию после подключения
AUTH_TOKEN = os.getenv("WS_SECRET")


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
    t = json.dumps(snapshot,default=json_serializer,ensure_ascii=False)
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


async def main(host: str, port: int, config={}):
    api_key = os.getenv("API_KEY")
    api_url = os.getenv("API_URL")
    if not api_key or not api_url:
        raise SystemExit("Задай AKIMA_API_KEY и AKIMA_API_URL")
    config.update({
        "FISH_KEY": os.getenv("FISH_KEY"),
        'ID':os.getenv('TELEGRAM_OWNER_ID'),
        'OPEN_WEATHER':os.getenv("OPEN_WEATHER"),
        'GITHUB_TOKEN':os.getenv("GITHUB_TOKEN")
    })
    akima = Akima(
        api_key=api_key,
        api_url=api_url,
        config=config
    )
    # akima = None

    if akima.telegram is not None:
        log.info(f'Telegram messages started! Only from {akima.telegram_owner_id}')
        akima.telegram.start_polling_async(
            akima.on_telegram_message, allowed_ids=[akima.telegram_owner_id,804110948]
        )

    log.info("Инициализация агента...")
    init_text = await akima.init()
    log.info(f'Init text: {init_text}')
    log.info("Агент готов")

    async def handler_with_akima(ws):
        await handler(akima, ws)

    set_auth_token(AUTH_TOKEN)
    async with websockets.serve(handler_with_akima, host, port,process_request=process_request):
        log.info(f"WebSocket-сервер Акимы слушает ws://{host}:{port}")
        await asyncio.Future()


if __name__ == "__main__":
    load_dotenv(".env.prod")
    AUTH_TOKEN = os.getenv("WS_SECRET")
    try:
        asyncio.run(main(
            os.getenv("WS_HOST"), int(os.getenv("WS_PORT")), {
                'local_storage': int(os.getenv("USE_MYSQL_LITE")) == 1,
                'bd_ip': os.getenv("REMOTE_DB_IP"),
                'bd_user': os.getenv('REMOTE_DB_USER'),
                'bd_password': os.getenv('REMOTE_DB_PSW'),
                'dev': os.getenv("DEV").lower() == "true",
            }))
    except KeyboardInterrupt:
        log.info("Остановка сервера")

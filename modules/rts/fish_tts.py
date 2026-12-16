from __future__ import annotations

import asyncio
import queue
import threading
import traceback
from collections.abc import Callable
from pathlib import Path

import msgpack
import websockets


class FishTTS:
    name = "tts"
    """
    Постоянный Fish Audio WebSocket.

    Основной интерфейс для синхронного кода:

        tts.start()
        tts.feed("Привет")
        tts.feed(", как дела?")
        tts.finish()
        tts.wait()

    feed() НЕ блокирует LLM.
    """

    WSS_URL = "wss://api.fish.audio/v1/tts/live"

    def __init__(
            self,
            config,
            sample_rate: int = 44100,
            chunk_length: int = 100,
            latency: str = "balanced",
            on_audio: Callable[[bytes], None] | None = None,

    ):
        self.on_audio = on_audio
        self.api_key = config.fish_api_key
        self.model = config.fish_model
        self.reference_id = config.fish_reference_id

        self.sample_rate = sample_rate
        self.chunk_length = chunk_length
        self.latency = latency

        # LLM -> TTS
        self._command_queue: queue.Queue[tuple[str, str | None]] = queue.Queue()

        # Fish -> Audio
        self._audio_queue: queue.Queue[bytes | None] = queue.Queue()

        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

        self._started = threading.Event()
        self._finished = threading.Event()

        self._stop_requested = False
        self._error: Exception | None = None

    @property
    def _headers(self):
        return {
            "Authorization": f"Bearer {self.api_key}",
            "model": self.model,
        }

    # ------------------------------------------------------------------
    # PUBLIC API
    # ------------------------------------------------------------------

    def prompt_block(self) -> str:
        try:
            wm = Path("prompts") / 'tts_module.md'
            with open(wm, "r", encoding="utf-8") as f:
                return f.read()
        except Exception:
            traceback.print_exc()
            return ''

    @staticmethod
    def is_enabled(config) -> bool:
        return config.enable_tts

    def get_tools(self) -> list:
        return []

    def start(self):
        print("[FishTTS] start()", flush=True)

        if self._thread and self._thread.is_alive():
            print("[FishTTS] thread already alive", flush=True)
            return

        print("[FishTTS] starting new WebSocket", flush=True)

        self._stop_requested = False
        self._error = None

        self._started.clear()
        self._finished.clear()

        # ЖЕСТКИЙ ФИКС: Вместо очистки старых очередей,
        # создаем абсолютно новые чистые объекты.
        # Это гарантирует, что старый 'None' не убьет новый плеер!
        self._command_queue = queue.Queue()
        self._audio_queue = queue.Queue()

        self._thread = threading.Thread(
            target=self._thread_main,
            daemon=True,
        )

        self._thread.start()

        if not self._started.wait(timeout=10):
            raise RuntimeError("FishTTS failed to start")

        if self._error:
            raise self._error

        print("[FishTTS] started", flush=True)

    def feed(self, text: str):
        print(
            f"[FishTTS] feed: {text!r}, "
            f"stopped={self._stop_requested}",
            flush=True,
        )

        if not text:
            return

        if self._stop_requested:
            print("[FishTTS] feed ignored: stopped", flush=True)
            return

        self._command_queue.put(("text", text))

    def flush(self):
        print("[FishTTS] flush()", flush=True)

        if self._stop_requested:
            print("[FishTTS] flush ignored: stopped", flush=True)
            return

        self._command_queue.put(("flush", None))

    def finish(self):
        print("[FishTTS] finish()", flush=True)

        if self._stop_requested:
            return

        self._stop_requested = True
        self._command_queue.put(("stop", None))

    def interrupt(self):
        print("[FishTTS] interrupt()", flush=True)

        self._stop_requested = True

        self._clear_queue(self._command_queue)
        self._clear_queue(self._audio_queue)

        # ФИКС: Толкаем None в аудио-очередь, чтобы вывести _player из бесконечного ожидания!
        self._audio_queue.put(None)

        # Разбудить sender команду
        self._command_queue.put(("stop", None))

        if self._loop and self._loop.is_running():
            asyncio.run_coroutine_threadsafe(
                self._close_ws(),
                self._loop,
            )

    def wait(self, timeout: float | None = None):
        """
        Ждём, пока Fish закончит генерацию и audio playback.
        """
        if not self._finished.wait(timeout):
            raise TimeoutError("FishTTS did not finish in time")

        if self._error:
            raise self._error

    def close(self):
        print("[FishTTS] close() requested", flush=True)
        self.interrupt()

        if self._thread and self._thread.is_alive():
            # Ждем до победного (до 1-2 секунд), пока тред полностью завершит работу в ОС
            self._thread.join(timeout=2.0)
            print("[FishTTS] thread successfully destroyed", flush=True)

        self._thread = None
        self._loop = None

    # ------------------------------------------------------------------
    # THREAD
    # ------------------------------------------------------------------

    def _thread_main(self):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)

        try:
            self._loop.run_until_complete(self._run())
        except Exception as e:
            self._error = e
        finally:
            self._finished.set()

            self._loop.close()
            self._loop = None

    # ------------------------------------------------------------------
    # ASYNC
    # ------------------------------------------------------------------

    async def _run(self):
        async with websockets.connect(
                self.WSS_URL,
                additional_headers=self._headers,
                max_size=None,
        ) as ws:

            self._ws = ws

            await self._send_event({
                "event": "start",
                "request": {
                    "text": "",
                    "format": "pcm",
                    "sample_rate": self.sample_rate,
                    "chunk_length": self.chunk_length,
                    "reference_id": self.reference_id,
                    "latency": self.latency,
                },
            })

            self._started.set()

            sender = asyncio.create_task(
                self._sender()
            )

            receiver = asyncio.create_task(
                self._receiver()
            )

            player = asyncio.create_task(
                self._player()
            )

            try:
                await asyncio.gather(
                    sender,
                    receiver,
                    player,
                )

            except asyncio.CancelledError:
                raise

            finally:
                for task in (
                        sender,
                        receiver,
                        player,
                ):
                    if not task.done():
                        task.cancel()

                await asyncio.gather(
                    sender,
                    receiver,
                    player,
                    return_exceptions=True,
                )

    async def _sender(self):
        """
        Единственная точка, которая пишет команды в Fish WebSocket.

        ВАЖНО:
            text -> flush
        всегда отправляются именно в этом порядке.
        """

        while True:
            command, value = await asyncio.to_thread(
                self._command_queue.get,
            )

            print(
                f"[FishTTS] sender command={command!r} "
                f"value={value!r}",
                flush=True,
            )

            if command == "text":
                await self._send_event({
                    "event": "text",
                    "text": value,
                })

            elif command == "flush":
                await self._send_event({
                    "event": "flush",
                })

            elif command == "stop":
                await self._send_event({
                    "event": "stop",
                })
                return

    async def _receiver(self):
        try:
            async for raw in self._ws:
                message = msgpack.unpackb(raw, raw=False)
                event = message.get("event")

                # ДОБАВЬ ЭТУ СТРОКУ ДЛЯ ТЕСТА:
                # print(
                #     f"[FishTTS Debug] event={event!r}, "
                #     f"keys={list(message.keys())}",
                #     flush=True,
                # )

                if event == "audio":
                    audio = message.get("audio")
                    if audio:
                        # ТАКЖЕ ДЛЯ ТЕСТА ДОБАВЬ ЛОГ БАЙТ:
                        # print(f"[FishTTS Debug] Получено {len(audio)} байт звука", flush=True)
                        await asyncio.to_thread(self._audio_queue.put, audio)

                elif event == "finish":
                    reason = message.get("reason")
                    print(
                        f"[FishTTS] finish event: reason={reason!r}",
                        flush=True,
                    )

                    # Сигнализируем player, что больше аудио не будет.
                    await asyncio.to_thread(
                        self._audio_queue.put,
                        None,
                    )

                    return

        except websockets.ConnectionClosed as e:
            # ИСПРАВЬ ТУТ, ЧТОБЫ ВИДЕТЬ КОД ЗАКРЫТИЯ СОЕДИНЕНИЯ:
            print(f"[FishTTS Error] WebSocket закрылся! Код: {e.code}, Причина: {e.reason}", flush=True)
            if not self._stop_requested:
                raise

    async def _player(self):
        """
        Fish PCM -> внешний audio callback.
        """

        while True:

            audio = await asyncio.to_thread(
                self._audio_queue.get,
            )

            if audio is None:
                return

            if self.on_audio:
                self.on_audio(audio)

    async def _send_event(self, event: dict):
        data = msgpack.packb(
            event,
            use_bin_type=True,
        )

        await self._ws.send(data)

    async def _close_ws(self):
        try:
            await self._ws.close()
        except Exception:
            pass

    @staticmethod
    def _clear_queue(q):
        try:
            while True:
                q.get_nowait()
        except queue.Empty:
            pass

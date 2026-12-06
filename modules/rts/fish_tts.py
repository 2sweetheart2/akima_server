from __future__ import annotations

import asyncio
import queue
import threading
from collections.abc import Callable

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
        return """ ## STREAMING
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

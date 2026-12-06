import asyncio
import traceback

from schemas import LocalTimer, TimerType


class TimerManager:
    name: "timer_manager"

    def __init__(self, telegram_callback, msg_box_callback):
        self.telegram_callback = telegram_callback
        self.msg_box_callback = msg_box_callback
        self.tasks = {}
        self.loop: asyncio.AbstractEventLoop = None

    def init(self):
        self.loop = asyncio.get_running_loop()

    def add_timer(self, timer: LocalTimer):
        if self.loop and self.loop.is_running():
            self.loop.call_soon_threadsafe(self._create_timer, timer)
        else:
            raise RuntimeError('TimerManager not initialized: call init() first')

    def _create_timer(self, timer: LocalTimer):
        print(f"Creating asyncio task for timer: {timer.name}")

        # ФИКС, главный баг: мы УЖЕ находимся в потоке event loop,
        # поэтому старую задачу отменяем синхронно, а НЕ через call_soon_threadsafe.
        #
        # Раньше здесь вызывался self.cancel_timer(timer.name), который
        # откладывал отмену через call_soon_threadsafe. Колбэк _cancel вставал
        # в очередь событий ПОСЛЕ создания новой задачи, а выполнялся уже тогда,
        # когда self.tasks[timer.name] указывал на новую задачу. В итоге
        # cancel_timer прибивал только что созданный таймер: он умирал,
        # не отсчитав ни секунды, а старая задача, если была, наоборот
        # оставалась жить в фоне.
        old_task = self.tasks.pop(timer.name, None)
        if old_task is not None and not old_task.done():
            old_task.cancel()

        task = asyncio.create_task(self._wait_trigger(timer))
        self.tasks[timer.name] = task

    async def _wait_trigger(self, trigger: LocalTimer):
        try:
            await asyncio.sleep(trigger.time_in_seconds)
            await self._invoke_trigger(trigger)
        except asyncio.CancelledError:
            print(f"Timer {trigger.name} was cancelled.")
        except Exception:
            traceback.print_exc()
        finally:
            if self.tasks.get(trigger.name) == asyncio.current_task():
                self.tasks.pop(trigger.name, None)

    async def _invoke_trigger(self, trigger: LocalTimer):
        print(f"Trigger invoke! {trigger.name}")
        if trigger.type == TimerType.TELEGRAM:
            await self.telegram_callback(trigger)
        elif trigger.type == TimerType.MSG_BOX:
            await self.msg_box_callback(trigger)

    def cancel_timer(self, name: str):
        """Отмена конкретного таймера по имени (можно вызывать из любого потока)"""

        def _cancel():
            task = self.tasks.pop(name, None)
            if task and not task.done():
                task.cancel()

        if self.loop and self.loop.is_running():
            self.loop.call_soon_threadsafe(_cancel)

    def cancel_all(self):
        """Отмена всех активных таймеров"""

        def _cancel_all():
            for task in self.tasks.values():
                if not task.done():
                    task.cancel()
            self.tasks.clear()

        if self.loop and self.loop.is_running():
            self.loop.call_soon_threadsafe(_cancel_all)

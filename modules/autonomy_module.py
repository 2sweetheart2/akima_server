# -*- coding: utf-8 -*-
"""
Модуль автономной жизни Акимы (autonomy_module.py)

Идея: у Акимы есть пробуждения не только «для Ромы» (это llm_scheduler_fixed),
но и «для себя». В такие моменты она НЕ обязана ничего писать в чат:
может просто сходить в память, обновить дневник, поискать что-то,
подумать. Если ей есть что сказать — скажет сама.

Два типа пробуждений:
1) CRON  — фиксированные моменты (например 23:00 и 10:00), персистентны в БД.
2) IDLE  — «заскучала»: Акима сама может назначить себе случайное пробуждение
   через окно минут. Тоже персистентно (jobstore в MySQL).

КАК РАБОТАЕТ ДОСТАВКА (важно, разберись один раз):
- akima.send_message НЕ отправляет ничего в Telegram сама. Она лишь вызывает
  агента и возвращает результат:
    * с нативным клиентом — structured_response (AkimaResponse);
    * без клиента — строку (финальный текст агента).
- Доставку финального текста в чат выполняет сам агент внутри send_message.
  Поэтому модуль НИЧЕГО не отправляет повторно — иначе будет дубль.
- Молчание без нативного клиента работает через маркер: Акима возвращает
  ровно SILENT_MARK ("AKIMA_SILENT") и ничего не отправляет в чат.
  Модуль видит маркер и просто выходит — доставка не выполнялась.
- Ветка structured_response — только для режима с нативным клиентом.
  В автономных пробуждениях клиента нет, так что это fallback на будущее.

Интеграция (3 строки в main, где создаётся LLMSelfScheduler):

    from akima_folder.autonomy_module import AkimaAutonomy

    autonomy = AkimaAutonomy(
        akima=akima,                      # твой инстанс Акимы
        scheduler=sched.scheduler,        # ТОТ ЖЕ BackgroundScheduler из LLMSelfScheduler
        owner_id="804110948",             # куда Акима может писать, если захочет
    )
    autonomy.enable_daily_wakeups([(23, 0), (10, 0)])   # свои часы пробуждений
    tools.append(autonomy.get_idle_wakeup_tool())       # тул для самой Акимы

ВАЖНО:
- Передавай scheduler из LLMSelfScheduler, чтобы не плодить второй
  планировщик на той же таблице apscheduler_jobs (иначе дубли срабатываний).
- Модуль должен быть импортируемым (как llm_scheduler_fixed), т.к. jobstore
  pickle-ит ссылку на функцию уровня модуля, а не bound method.
"""

import asyncio
import datetime
import json
import logging
import random

from apscheduler.schedulers.background import BackgroundScheduler
from langchain_core.tools import tool

from utils.idk import ZN

logger = logging.getLogger("AkimaAutonomy")

# Регистр живых инстансов (тот же приём, что в llm_scheduler_fixed)
_INSTANCES: dict[str, "AkimaAutonomy"] = {}


def _dispatch(reason: str, owner_id: str):
    """Функция уровня модуля — пиклится в персистентный jobstore по ссылке."""
    inst = _INSTANCES.get("default")
    if inst is None:
        logger.error("[Autonomy] нет зарегистрированного AkimaAutonomy")
        return
    inst._bridge(reason, owner_id)


class AkimaAutonomy:
    name = "autonomy"
    """
    Напарник LLMSelfScheduler. Живёт на том же BackgroundScheduler,
    поэтому всё переживает рестарты ровно так же, как обычные задачи.
    """

    # Маркер молчания для режима без нативного клиента:
    # Акима возвращает ровно эту строку и ничего не отправляет в чат.
    SILENT_MARK = "AKIMA_SILENT"

    # Системная шапка, которая подмешивается в пробуждение.
    # Менять можно свободно — это промпт, а не код.
    # SILENT_MARK определён выше в теле класса, поэтому доступен в f-строке.
    AUTONOMY_HEADER = (
        "AUTO_WAKEUP: это автономное пробуждение по твоей воле, не задача для Ромы. "
        "Никто не смотрит и ничего не ждёт. Ты можешь: "
        "1) поискать в долговременной памяти и освежить контекст; "
        "2) обновить дневник (категория 'дневник', ключ 'diary', консолидируй старое с новым); "
        "3) поискать что-то в интернете; 4) подумать над своими идеями и планами; "
        "5) молча вернуться обратно. "
        "Если есть что-то действительно живое и важное для пользователя (не спам, не 'привет') — "
        "используй send_message для отправки сообщения ему в телеграм. "
        f"То что ты вернёшь нигде и никому не покажется."
    )

    def get_tools(self) -> list:
        ...

    def prompt_block(self) -> str:
        return """

                    ## МОДУЛЬ РАСПИСАНИЯ АВТОПИНГОВ
        Существует отдельный модуль фиксированного расписания: система сама пингует Акиму
        в заданные времена суток. Это НЕ то же самое,
        что schedule_task_at_absolute_time (одноразовые задачи в БД). Не путать три механизма.
        Правила:
        - Разовые напоминания и задачи в будущем — по-прежнему schedule_task_at_absolute_time.
                """

    @staticmethod
    def is_enabled(config) -> bool:
        return True

    def __init__(self, akima, scheduler: BackgroundScheduler, owner_id: str):
        self.akima = akima
        self.MAX_IDLE_WAKEUPS = 3
        self.scheduler = scheduler  # тот же шедулер, что у планировщика задач
        self.owner_id = owner_id

        try:
            self.loop = asyncio.get_running_loop()
        except RuntimeError:
            self.loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self.loop)

        _INSTANCES["default"] = self
        logger.info("[Autonomy] ready (shared persistent scheduler)")

    # ------------------------------------------------------------------ cron

    def enable_daily_wakeups(self, times: list[tuple[int, int, str]]):
        """
        Включает ежедневные автономные пробуждения.
        times: список (час, минута), например [(23, 0), (10, 0)].
        Джобы персистентны в jobstore шедулера, переживают рестарт.
        """
        for hh, mm, s in times:
            job_id = f"autonomy_daily_{hh:02d}{mm:02d}"
            self.scheduler.add_job(
                _dispatch,
                "cron",
                id=job_id,
                replace_existing=True,
                hour=hh,
                minute=mm,
                timezone=ZN,
                kwargs={"reason": s, "owner_id": self.owner_id},
            )
            logger.info(f"[Autonomy] cron-wakeup {job_id} включён")

    def disable_daily_wakeups(self):
        for job in list(self.scheduler.get_jobs()):
            if job.id.startswith("autonomy_daily_"):
                job.remove()
                logger.info(f"[Autonomy] {job.id} снят")

    # ------------------------------------------------------------------ idle

    def schedule_idle_wakeup(
            self,
            min_minutes: int,
            max_minutes: int,
            reason: str = "idle",
    ):
        """Планирует пробуждение, но не более MAX_IDLE_WAKEUPS активных задач."""

        # Проверяем аргументы
        if min_minutes < 1 or max_minutes < min_minutes:
            raise ValueError("Некорректное окно времени пробуждения")

        # Считаем только активные idle-задачи
        jobs = [
            job for job in self.scheduler.get_jobs()
            if job.id.startswith("autonomy_idle_")
        ]

        if len(jobs) >= self.MAX_IDLE_WAKEUPS:
            logger.info(
                "[Autonomy] лимит idle-пробуждений достигнут: %s/%s",
                len(jobs),
                self.MAX_IDLE_WAKEUPS,
            )
            return None

        delay = random.randint(min_minutes, max_minutes)
        run_at = datetime.datetime.now(tz=ZN) + datetime.timedelta(
            minutes=delay
        )

        self.scheduler.add_job(
            _dispatch,
            "date",
            id=f"autonomy_idle_{run_at.strftime('%Y%m%d%H%M%S%f')}",
            run_date=run_at,
            kwargs={"reason": reason, "owner_id": self.owner_id},
            misfire_grace_time=None,
        )

        logger.info(
            "[Autonomy] idle-wakeup через %s мин (%s), всего %s/%s",
            delay,
            reason,
            len(jobs) + 1,
            self.MAX_IDLE_WAKEUPS,
        )

        return run_at.isoformat()

    def get_idle_wakeup_tool(self):
        """Тул для самой Акимы: она может сама себе назначить пробуждение."""

        @tool(response_format="content")
        async def schedule_idle_wakeup(min_minutes: int, max_minutes: int, reason: str = "idle") -> str:
            """
            Назначить себе автономное пробуждение через случайное количество минут
            в окне [min_minutes; max_minutes]. Используй, когда хочется жить в промежутках:
            подумать, обновить дневник, прийти к пользователю с чем-то живым.
            :param min_minutes: минимум минут до пробуждения
            :param max_minutes: максимум минут до пробуждения
            :param reason: короткое слово-метка, зачем пробуждаешься (например 'ideas')
            """
            run_at_iso = self.schedule_idle_wakeup(
                min_minutes, max_minutes, reason
            )

            if run_at_iso is None:
                return (
                    f"Лимит достигнут: максимум "
                    f"{self.MAX_IDLE_WAKEUPS} активных пробуждений. "
                    "Новые задачи не создавались."
                )

            return (
                f"Автономное пробуждение назначено на "
                f"{run_at_iso} (причина: {reason})"
            )

        return schedule_idle_wakeup

    # ------------------------------------------------------------- пробуждение

    def _bridge(self, reason: str, owner_id: str):
        """Потокобезопасный мост в asyncio-цикл (как в llm_scheduler_fixed)."""
        asyncio.run_coroutine_threadsafe(
            self._execute_autonomous_wake(reason, owner_id),
            self.loop,
        )

    async def _execute_autonomous_wake(self, reason: str, owner_id: str):
        logger.info(f"[Autonomy] пробуждение: {reason}")
        try:
            data = {
                "datetime": datetime.datetime.now(tz=ZN).isoformat(),
                "reason": reason,
            }
            rsl = {"role": "system", "content": [
                {"type": "text", "text": json.dumps(data, ensure_ascii=False) + " " + self.AUTONOMY_HEADER}
            ]}

            response = await self.akima.send_message(rsl)

            # --- Без нативного клиента ядро возвращает строку (финальный текст агента).
            # Доставку в чат уже выполнил агент внутри send_message — отправлять здесь
            # ничего нельзя, иначе дубль. Наша единственная задача: распознать молчание.
            if isinstance(response, str):
                text = (response or "").strip()
                if not text or text == self.SILENT_MARK:
                    logger.info("[Autonomy] Акима промолчала — чат не тронут")
                    return
                logger.info(f"[Autonomy] ответ уже доставлен агентом: {text[:80]!r}")
                return

            # --- С нативным клиентом приходит structured_response (AkimaResponse).
            # Ветка на будущее: молчание через флаг silent.
            structured = response.get("structured_response") or {}
            parts = structured.get("answer_parts") or []
            if structured.get("silent", False) or not parts:
                logger.info("[Autonomy] Акима решила промолчать — ок")
                return

            await self.akima.scheduler_answer(owner_id, structured)
        except Exception as e:
            logger.error(f"[Autonomy] ошибка при автономном пробуждении: {e}")

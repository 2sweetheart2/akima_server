import asyncio
import datetime
import json
import logging

from zoneinfo import ZoneInfo
from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore
from apscheduler.schedulers.background import BackgroundScheduler
from sqlalchemy import create_engine, text
from langchain_core.tools import tool

# Настройка логирования, чтобы видеть срабатывание задач
from utils.idk import ZN

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("LLMSelfScheduler")

# Реестр экземпляров на уровне модуля.
# Джоба находит здесь живой инстанс в момент срабатывания,
# потому что bound method нельзя пиклить в персистентный jobstore.
_INSTANCES: dict[str, "LLMSelfScheduler"] = {}


def _dispatch(user_id: str, self_prompt: str):
    """
    Функция уровня модуля — именно она передаётся в add_job вместо bound method.
    Pickle хранит только ссылку (модуль + имя функции), а не объект,
    поэтому задача нормально сериализуется в MySQL и восстанавливается после перезапуска.
    """
    sched = _INSTANCES.get("default")
    if sched is None:
        logger.error("[APScheduler] нет зарегистрированного LLMSelfScheduler")
        return
    sched._sync_worker_bridge(user_id, self_prompt)





class LLMSelfScheduler:
    def __init__(self, db_url: str, akima: "Akima"):
        self.akima = akima

        try:
            self.loop = asyncio.get_running_loop()
        except RuntimeError:
            self.loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self.loop)

        # Проверяем БД ДО запуска APScheduler
        engine = create_engine(
            db_url,
            pool_pre_ping=True,
        )

        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))

        logger.info("[APScheduler] MySQL connection OK")

        job_stores = {
            "default": SQLAlchemyJobStore(
                url=db_url,
                engine_options={
                    "pool_pre_ping": True,
                },
            )
        }

        self.scheduler = BackgroundScheduler(
            jobstores=job_stores
        )

        _INSTANCES["default"] = self

        try:
            self.scheduler.start()
            logger.info("[APScheduler] scheduler started")
        except Exception:
            logger.exception("[APScheduler] scheduler.start() FAILED")
            raise
        try:
            with engine.connect() as conn:
                tables = conn.execute(text("SHOW TABLES")).fetchall()
                logger.info(
                    "[APScheduler] MySQL tables: %s",
                    tables
                )
        except Exception:
            logger.exception("[APScheduler] SHOW TABLES failed")
        logger.info("[APScheduler] scheduler started")

    async def _execute_delayed_call(self, user_id: str, self_prompt: str):
        logger.info(f"[APScheduler] caller {user_id}...")
        try:
            data = {'datetime': datetime.datetime.now(ZN).isoformat()}

            rsl = {'role': 'system', 'content': [
                {'type': 'text', 'text': json.dumps(data) + ' ' + self_prompt}]}
            response = await self.akima.send_message(rsl)
            if isinstance(response, str):
                structured = response
            else:
                structured = response.get("structured_response")

                if structured is None:
                    result = await self.akima.send_message(
                        "Ты не вернула structured_response. Ответь СЕЙЧАС строго "
                        "валидным AkimaResponse с answer_parts."
                    )
                    structured = result.get("structured_response")
                    structured = "\n\n".join(p.text for p in structured.answer_parts if p.text)
            await self.akima.scheduler_answer(user_id, structured)
        except Exception as e:
            logger.error(f"Ошибка при выполнении отложенного вызова: {e}")

    def _sync_worker_bridge(self, user_id: str, self_prompt: str):
        """
        Синхронный мост-переходник.
        APScheduler вызывает этот метод в потоке, а этот метод безопасно
        пробрасывает асинхронную корутину в основной asyncio-цикл.
        """
        asyncio.run_coroutine_threadsafe(
            self._execute_delayed_call(user_id, self_prompt),
            self.loop
        )

    def get_tool(self):
        tz = ZoneInfo("Europe/Moscow")

        @tool(response_format="content")
        async def schedule_task_at_absolute_time(user_id: str, run_at_iso: str, self_prompt: str) -> str:
            """
            Запланировать отправку сообщения или выполнение задачи на точную дату и время в будущем.
            Используй этот инструмент ТОЛЬКО после того, как вычислишь точную целевую дату в ISO формате
            с помощью инструментов сдвига времени (TimeToolkit).

            :param user_id: Идентификатор пользователя (ID чата), куда отправить ответ.
            :param run_at_iso: Точная дата и время в формате ISO 8601 (например, из shifted_date_iso).
            :param self_prompt: Инструкция для самого себя на будущее (что именно нужно написать/сделать).
            """
            logger.info(f'[APScheduler] create task for {user_id}, with {self_prompt}')
            try:
                # Парсим строку ISO, которую вернул LLMTimeToolkit.shift_time
                run_time = datetime.datetime.fromisoformat(run_at_iso)

                # Если в ISO строке не было таймзоны, подставляем дефолтную
                if run_time.tzinfo is None:
                    run_time = run_time.replace(tzinfo=tz)

                job = self.scheduler.add_job(
                    _dispatch,  # функция уровня модуля, НЕ bound method
                    'date',
                    run_date=run_time,
                    args=[user_id, self_prompt],
                    misfire_grace_time=None,  # выполнить, даже если ПК был выключен в момент срабатывания
                )

                return f"Успешно сохранено в БД. Задача {job.id} запланирована на время: {run_at_iso}"
            except ValueError as e:
                return f"Ошибка: Передан неверный формат ISO даты. Оригинальная ошибка: {str(e)}"
            except Exception as e:
                return f"Внутренняя ошибка при сохранении задачи: {str(e)}"

        return schedule_task_at_absolute_time

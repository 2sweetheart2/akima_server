
from datetime import datetime, timezone

from langchain.agents import AgentState
from langchain.agents.middleware import SummarizationMiddleware
from langgraph.graph.message import REMOVE_ALL_MESSAGES
from langchain_core.messages import RemoveMessage


class IdleAgentState(AgentState):
    last_activity_at: float | None


class IdleSummarizationMiddleware(SummarizationMiddleware):
    state_schema = IdleAgentState

    def __init__(
        self,
        *,
        idle_timeout_seconds: int = 1800,
        **kwargs,
    ):
        # Отключаем автоматический триггер по токенам.
        super().__init__(trigger=None, **kwargs)
        self.idle_timeout_seconds = idle_timeout_seconds

    async def abefore_agent(self, state, runtime):
        messages = state["messages"]
        now = datetime.now(timezone.utc).timestamp()
        last = state.get("last_activity_at")

        # Первый запуск: пока нет предыдущей активности,
        # просто сохраняем время.
        if last is None:
            return {"last_activity_at": now}

        # С момента последней активности прошло меньше 30 минут.
        if now - last < self.idle_timeout_seconds:
            return {"last_activity_at": now}

        # После простоя суммаризировать нечего.
        if not messages:
            return {"last_activity_at": now}

        self._ensure_message_ids(messages)

        # Оставляем последние 10 сообщений.
        cutoff = self._determine_cutoff_index(messages)

        if cutoff <= 0:
            return {"last_activity_at": now}

        old_messages, recent_messages = self._partition_messages(
            messages, cutoff
        )

        if not old_messages:
            return {"last_activity_at": now}

        # Создаём сводку старой истории.
        # Если модель выдаст ошибку, исключение не даст
        # незаметно заменить историю некорректной сводкой.
        summary = await self._acreate_summary(old_messages)
        summary_messages = self._build_new_messages(summary)

        # Удаляем старую историю и сохраняем сводку
        # вместе с последними сообщениями.
        return {
            "messages": [
                RemoveMessage(id=REMOVE_ALL_MESSAGES),
                *summary_messages,
                *recent_messages,
            ],
            "last_activity_at": now,
        }

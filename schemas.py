from __future__ import annotations
from datetime import datetime
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import List, Optional

from pydantic import BaseModel, Field, field_validator

from utils.idk import ZN


class AkimaAnswer(BaseModel):
    text: str = Field(
        description="Твой живой ответ пользователю на русском языке. Категорически БЕЗ эмодзи, БЕЗ скобок и БЕЗ звездочек."
    )

    thought_emotion: str = Field(
        description="Опиши человеческим языком, какую эмоцию или жест ты сейчас изображаешь (например: 'дразнюсь и показываю язык', 'застенчиво улыбаюсь'). Это сообщение отправится другой модели отвечающей за твоё визуальное отображение. Не передавай никакие упоминания о людей, личностях и вещах"
    )


class AkimaResponse(BaseModel):
    answer_parts: List[AkimaAnswer] = Field(
        description="Используется, если необходимо в одном ответе несколько раз поменять эмоции")




class CalendarEventType(Enum):
    NONE = "none"
    DAILY = "daily"
    WEEKLY = "weekly"
    YEARLY = "yearly"


class CalendarEvent(BaseModel):
    title: str = Field(
        ..., min_length=1, description="Название календарного события"
    )
    start_datetime: datetime = Field(
        ..., description="Дата и время начала события"
    )
    end_datetime: datetime | None = Field(
        default=None, description="Опциональная дата и время окончания события"
    )
    recurrence: CalendarEventType = Field(
        default=CalendarEventType.NONE, description="Тип повторения события"
    )
    description: str | None = Field(
        default=None, description="Подробное описание события"
    )
    recurrence_rule: str | None = Field(
        default=None,
        description="Дополнительное правило повторений (например, '0,2' для пн,ср)",
    )

    # Кастомный валидатор для проверки бизнес-логики (Pydantic v2)
    @field_validator("recurrence_rule")
    @classmethod
    def validate_recurrence_rule(cls, v: str | None, info) -> str | None:
        if v is None:
            return v
        values = info.data
        if values.get("recurrence") == CalendarEventType.WEEKLY:
            try:
                days = [int(d.strip()) for d in v.split(",") if d.strip()]
                if not all(0 <= d <= 6 for d in days):
                    raise ValueError(
                        "Дни недели должны быть в диапазоне от 0 (Пн) до 6 (Вс)"
                    )
            except ValueError:
                raise ValueError(
                    "Правило для еженедельного повторения должно быть строкой чисел через запятую (например, '0,2')"
                )
        return v


@dataclass
class MyContext:
    # messages: List[MyMessage] = field(default_factory=list)
    # character_state: AvatarState = None
    current_datetime: datetime


class MyContext2(BaseModel):
    # messages: List[MyMessage] = field(default_factory=list)
    # character_state: AvatarState = None
    current_datetime: datetime = Field(description="Текущая дата и время", default=datetime.now(ZN))


class FolderPermission(BaseModel):
    """Модель, описывающая права доступа к конкретной директории"""
    folder_path: str | Path = Field(description="Абсолютный путь к папке")
    read: bool = Field(default=False, description="Разрешено ли чтение и просмотр")
    write: bool = Field(default=False, description="Разрешено ли создание и изменение файлов")
    delete: bool = Field(default=False, description="Разрешено ли удаление")


@dataclass
class Timer:
    name: str
    time_in_seconds: int
    message: str
    long_live: bool = False
    id: int | None = None


class TimerType(str, Enum):
    MSG_BOX = "msg_box"
    TELEGRAM = "telegram"


@dataclass
class LocalTimer:
    name: str
    time_in_seconds: int
    message: str
    # Разрешены только эти три строки
    type: TimerType


class InternetSearchResult(BaseModel):
    title: str = Field(description='Title of the web page')
    description: str = Field(description='Description of the web page', default='')
    url: str = Field(description='Url of the web page')


class PageElement(BaseModel):
    """Базовый класс для всех элементов страницы"""
    tag: str
    text: str = ""


class TextBlock(PageElement):
    """Текстовые блоки: абзацы, заголовки, списки"""
    is_header: bool = False
    header_level: Optional[int] = None


class ButtonElement(PageElement):
    """Кнопки и ссылки (интерактивные элементы)"""
    url: Optional[str] = None
    is_link: bool = True


class MediaElement(PageElement):
    """Картинки, видео и файлы для скачивания"""
    src_url: Optional[str] = None
    alt_text: Optional[str] = None


class ParsedPage(BaseModel):
    """Итоговый читаемый объект всей веб-страницы"""
    url: str
    title: Optional[str] = None
    # Используем Union-типы для корректной сериализации списка элементов
    elements: List[TextBlock | ButtonElement | MediaElement] = Field(default_factory=list)





class GoalStatus(str, Enum):
    """Статусы жизненного цикла цели"""
    ACTIVE = "active"
    DONE = "done"
    FROZEN = "frozen"


class SubTaskBase(BaseModel):
    """Базовая схема подзадачи для создания/обновления"""
    title: str = Field(
        description="Название шага или подзадачи",
        min_length=1
    )
    position: int = Field(
        description="Порядковый номер шага (начиная с 0 или 1)"
    )


class SubTaskCreate(SubTaskBase):
    """Схема, используемая моделью, когда она создает новые шаги к цели"""
    done: bool = Field(
        default=False,
        description="Статус выполнения шага"
    )


class SubTask(SubTaskBase):
    """Полная модель подзадачи, извлеченная из базы данных"""
    id: int = Field(description="Уникальный ID подзадачи в БД")
    goal_id: int = Field(description="ID родительской цели")
    done: bool = Field(description="Выполнен ли шаг")

    class Config:
        from_attributes = True


class GoalBase(BaseModel):
    """Базовая схема цели"""
    title: str = Field(
        description="Формулировка цели пользователя",
        min_length=1
    )
    deadline: Optional[datetime] = Field(
        default=None,
        description="Дата и время дедлайна (ISO формат). Nullable, если цель бессрочная"
    )


class GoalCreate(GoalBase):
    """Схема, которую возвращает ИИ (response_format), когда хочет создать новую цель вместе с шагами"""
    status: GoalStatus = Field(
        default=GoalStatus.ACTIVE,
        description="Начальный статус цели"
    )
    subtasks: List[SubTaskCreate] = Field(
        default_factory=list,
        description="Список предварительных шагов для достижения цели"
    )


class Goal(GoalBase):
    """Полная модель цели со всеми подзадачами, выгружаемая из БД"""
    id: int = Field(description="Уникальный ID цели в БД")
    status: GoalStatus = Field(description="Текущий статус цели")
    created_at: datetime = Field(description="Время создания цели")
    subtasks: List[SubTask] = Field(
        default_factory=list,
        description="Список всех шагов, привязанных к этой цели"
    )

    class Config:
        from_attributes = True

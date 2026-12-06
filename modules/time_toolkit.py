import calendar
from datetime import datetime, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

# ==========================================
# Схемы ответов (Response Models) для LLM
# ==========================================
from utils.idk import ZN, set_zn


class CurrentTimeInfo(BaseModel):
    """Информация о текущем времени и часовом поясе."""
    current_iso: str = Field(description="Текущая дата и время в формате ISO 8601")
    date: str = Field(description="Текущая дата в формате YYYY-MM-DD")
    time: str = Field(description="Текущее время в формате HH:MM:SS")
    weekday: str = Field(description="Название дня недели на английском (например, Monday)")
    day_of_week_index: int = Field(description="Индекс дня недели (0 = Понедельник, 6 = Воскресенье)")
    timezone: str = Field(description="Текущий часовой пояс")


class CalendarView(BaseModel):
    """Текстовая сетка календаря для визуального анализа моделью."""
    target_year: int = Field(description="Год календаря")
    target_month: int = Field(description="Месяц календаря")
    calendar_grid: str = Field(description="Текстовая сетка месяца, где неделя начинается с понедельника")


class TimeShiftResult(BaseModel):
    """Результат изменения (сдвига) времени."""
    base_date_iso: str = Field(description="Исходная дата в формате ISO")
    shifted_date_iso: str = Field(description="Полученная дата в формате ISO")
    shifted_date_human: str = Field(description="Читаемый формат даты YYYY-MM-DD HH:MM:SS")
    weekday: str = Field(description="Название дня недели полученной даты")


class DateDifferenceResult(BaseModel):
    """Результат вычисления разницы между двумя датами (Delta Time)."""
    total_days: int = Field(description="Полных дней между датами")
    total_hours: float = Field(description="Полная разница в часах (дробное число)")
    total_minutes: float = Field(description="Полная разница в минутах (дробное число)")
    human_readable_delta: str = Field(description="Разница в человекочитаемом формате (например, '5 days, 3:45:00')")
    comparison: str = Field(description="Какая дата позже (описание направления разницы)")


# ==========================================
# Основной Тулкит
# ==========================================

class LLMTimeToolkit:
    name = "timetool"
    """
    Инструментарий для LLM. Возвращает Pydantic-модели, которые легко
    интегрируются в Function Calling и автоматически валидируются.
    """

    def __init__(self, config):
        self.default_tz = ZoneInfo(config.default_timezone)
        set_zn(self.default_tz)

    def get_tools(self) -> list[StructuredTool]:
        return [StructuredTool.from_function(
            func=self.get_current_time_info,
            name="get_current_time_info",
            description="Возвращает текущую дату, время, день недели и часовой пояс"
        ),
            StructuredTool.from_function(
                func=self.get_calendar_view,
                name="get_calendar_view",
                description="Возвращает текстовую сетку календаря на выбранный или текущий месяц."
            ),
            StructuredTool.from_function(
                func=self.shift_time,
                name="shift_time",
                description="Сдвигает время вперед или назад (дельта) от текущего момента или заданной даты. Передавайте отрицательные значения для сдвига в прошлое."
            )]

    def prompt_block(self) -> str:
        return """TOOLS
- use tool `create_timer` for create timer. For example, if you need timer on 5 sec, and when it send you a message. Use only if user ask you to create timer
"""

    @staticmethod
    def is_enabled(config) -> bool:
        return True

    def _get_now(self) -> datetime:
        return datetime.now(ZN)

    def get_current_time_info(self) -> CurrentTimeInfo:
        """Возвращает текущую дату, время, день недели и часовой пояс для контекста LLM."""
        now = self._get_now()
        return CurrentTimeInfo(
            current_iso=now.isoformat(),
            date=now.strftime("%Y-%m-%d"),
            time=now.strftime("%H:%M:%S"),
            weekday=now.strftime("%A"),
            day_of_week_index=now.weekday(),
            timezone=str(now.tzinfo)
        )

    def get_calendar_view(self, year: Optional[int] = None, month: Optional[int] = None) -> CalendarView:
        """Возвращает текстовую сетку календаря на выбранный или текущий месяц."""
        now = self._get_now()
        y = year if year is not None else now.year
        m = month if month is not None else now.month

        cal = calendar.TextCalendar(firstweekday=0)

        return CalendarView(
            target_year=y,
            target_month=m,
            calendar_grid=cal.formatmonth(y, m)
        )

    def shift_time(self,
                   days: float = 0,
                   hours: float = 0,
                   minutes: float = 0,
                   weeks: float = 0,
                   base_date_iso: Optional[str] = None) -> TimeShiftResult:
        """
        Сдвигает время вперед или назад (дельта) от текущего момента или заданной даты.
        Передавайте отрицательные значения для сдвига в прошлое.
        """
        if base_date_iso:
            base_dt = datetime.fromisoformat(base_date_iso)
            if base_dt.tzinfo is None:
                base_dt = base_dt.replace(tzinfo=self.default_tz)
        else:
            base_dt = self._get_now()

        delta = timedelta(days=days, hours=hours, minutes=minutes, weeks=weeks)
        result_dt = base_dt + delta

        return TimeShiftResult(
            base_date_iso=base_dt.isoformat(),
            shifted_date_iso=result_dt.isoformat(),
            shifted_date_human=result_dt.strftime("%Y-%m-%d %H:%M:%S"),
            weekday=result_dt.strftime("%A")
        )

    def get_date_difference(self, date_iso_1: str, date_iso_2: str) -> DateDifferenceResult:
        """Вычисляет точную разницу (Delta Time) между двумя датами в формате ISO."""
        dt1 = datetime.fromisoformat(date_iso_1)
        dt2 = datetime.fromisoformat(date_iso_2)

        if dt1.tzinfo is None: dt1 = dt1.replace(tzinfo=self.default_tz)
        if dt2.tzinfo is None: dt2 = dt2.replace(tzinfo=self.default_tz)

        if dt1 > dt2:
            delta = dt1 - dt2
            direction = "Первая дата (date_iso_1) позже, чем вторая (date_iso_2)"
        else:
            delta = dt2 - dt1
            direction = "Вторая дата (date_iso_2) позже, чем первая (date_iso_1)"

        total_seconds = delta.total_seconds()

        return DateDifferenceResult(
            total_days=delta.days,
            total_hours=total_seconds / 3600,
            total_minutes=total_seconds / 60,
            human_readable_delta=str(delta),
            comparison=direction
        )


if __name__ == "__main__":
    tk = LLMTimeToolkit()
    print(tk.get_current_time_info())
    print(tk.get_calendar_view())

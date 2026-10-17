from typing import List, Optional

from pydantic import BaseModel, Field, ConfigDict


class APIError(Exception):
    """Класс для обработки ошибок, возникающих при запросах к API."""

    def __init__(self, message: str, status_code: int = None, response_data: dict = None):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.response_data = response_data

    def __str__(self):
        status_part = f" [Status: {self.status_code}]" if self.status_code else ""
        data_part = f" | Data: {self.response_data}" if self.response_data else ""
        return f"{self.message}{status_part}{data_part}"

class WeatherBaseModel(BaseModel):
    """Общие настройки моделей погоды."""

    model_config = ConfigDict(
        extra="ignore",
        str_strip_whitespace=True,
    )


class GeocodeResult(WeatherBaseModel):
    """Координаты и название найденного населённого пункта."""

    lat: float = Field(..., ge=-90, le=90, description="Широта")
    lon: float = Field(..., ge=-180, le=180, description="Долгота")
    city_name: str = Field(..., min_length=1, description="Название города")
    country_name: str = Field(..., min_length=1, description="Название страны")


class WeatherDescription(WeatherBaseModel):
    """Описание погодных условий."""

    main: str = Field(
        ...,
        description="Основная категория погоды, например Rain, Snow, Clear",
    )
    description: str = Field(
        ...,
        description="Подробное описание погодных условий",
    )


class MainWeatherData(WeatherBaseModel):
    """Температура, давление и влажность."""

    temp: float = Field(..., description="Температура воздуха, °C")
    feels_like: float = Field(..., description="Ощущаемая температура, °C")
    pressure: Optional[int] = Field(
        None,
        ge=0,
        description="Атмосферное давление, гПа",
    )
    humidity: int = Field(
        ...,
        ge=0,
        le=100,
        description="Относительная влажность, %",
    )


class WindData(WeatherBaseModel):
    """Показатели ветра."""

    speed: float = Field(
        ...,
        ge=0,
        description="Скорость ветра, м/с",
    )



# --- НОВЫЕ МОДЕЛИ ДЛЯ ПРОГНОЗОВ ---

class HourlyForecastItem(WeatherBaseModel):
    """Погодные условия в определённый момент времени."""

    dt: int = Field(..., description="Unix timestamp прогноза")
    main: MainWeatherData = Field(..., description="Температура и другие показатели")
    weather: List[WeatherDescription] = Field(
        default_factory=list,
        description="Описание погодных условий",
    )
    wind: WindData = Field(..., description="Ветер")
    dt_txt: str = Field(
        ...,
        description="Дата и время прогноза в ISO 8601",
    )

    @property
    def condition_text(self) -> str:
        """Первое текстовое описание погоды."""
        if not self.weather:
            return "Неизвестно"
        return self.weather[0].description


class HourlyForecastResult(WeatherBaseModel):
    """Почасовой прогноз погоды."""

    cnt: int = Field(..., ge=0, description="Количество записей прогноза")
    list: List[HourlyForecastItem] = Field(
        default_factory=list,
        description="Прогноз по часам",
    )


class DailyTemperature(WeatherBaseModel):
    """Температурные показатели за день и по времени суток."""

    day: float = Field(..., description="Дневная температура, °C")
    min: float = Field(..., description="Минимальная температура, °C")
    max: float = Field(..., description="Максимальная температура, °C")
    night: float = Field(..., description="Ночная температура, °C")
    eve: float = Field(..., description="Вечерняя температура, °C")
    morn: float = Field(..., description="Утренняя температура, °C")


class DailyForecastItem(WeatherBaseModel):
    """Прогноз погоды на один день."""

    dt: int = Field(..., description="Unix timestamp даты прогноза")
    temp: DailyTemperature = Field(..., description="Температуры по времени суток")
    pressure: int = Field(..., ge=0, description="Атмосферное давление, гПа")
    humidity: int = Field(..., ge=0, le=100, description="Влажность, %")
    weather: List[WeatherDescription] = Field(
        default_factory=list,
        description="Описание погодных условий",
    )
    speed: float = Field(..., ge=0, description="Скорость ветра, м/с")

    @property
    def condition_text(self) -> str:
        """Первое текстовое описание погоды."""
        if not self.weather:
            return "Неизвестно"
        return self.weather[0].description



class DailyForecastResult(WeatherBaseModel):
    """Прогноз погоды по дням."""

    cnt: int = Field(..., ge=0, description="Количество дней в прогнозе")
    list: List[DailyForecastItem] = Field(
        default_factory=list,
        description="Список дневных прогнозов",
    )


class WeatherResult(WeatherBaseModel):
    """Нормализованный результат текущей погоды."""

    main: MainWeatherData = Field(..., description="Температура, давление и влажность")
    weather: List[WeatherDescription] = Field(
        default_factory=list,
        description="Описание погодных условий",
    )
    wind: WindData = Field(..., description="Ветер")

    @property
    def condition_text(self) -> str:
        """Первое текстовое описание погоды."""
        if not self.weather:
            return "Неизвестно"
        return self.weather[0].description
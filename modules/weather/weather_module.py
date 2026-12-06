from collections import Counter
from datetime import datetime, timezone, date
from math import ceil
from statistics import mean
from typing import Union
from zoneinfo import ZoneInfo

import requests
from langchain_core.tools import StructuredTool

from modules.weather.objects import *
from modules.weather.open_meteo import OpenMeteo


class OpenWeather:
    def __init__(self, token):
        self.token = token

    def get_weather(self, lat: float, lon: float) -> Union[WeatherResult, APIError]:
        """Получение текущей погоды."""
        r = self.make_request("data", "2.5", "weather", {"lat": lat, "lon": lon, "units": "metric", "lang": 'ru'})
        if isinstance(r, APIError):
            return r

        return WeatherResult.model_validate(r)

    # --- НОВЫЕ МЕТОДЫ ДЛЯ ПРОГНОЗОВ ---

    def get_hourly_forecast(self, lat: float, lon: float, cnt: int = 24) -> Union[HourlyForecastResult, APIError]:
        """
        Получение почасового прогноза погоды (Доступно на Pro/Enterprise тарифах).
        @param cnt: Количество часов для прогноза (макс. 96).
        """
        params = {"lat": lat, "lon": lon, "units": "metric", "lang": "ru", "cnt": cnt}
        r = self.make_request("data", "2.5", "forecast/hourly", params)
        if isinstance(r, APIError):
            return r

        return HourlyForecastResult.model_validate(r)

    def get_daily_forecast(self, lat: float, lon: float, cnt: int = 16) -> Union[DailyForecastResult, APIError]:
        """
        Получение ежедневного прогноза погоды на 16 дней (Доступно на Pro/Enterprise тарифах).
        @param cnt: Количество дней для прогноза (от 1 до 16).
        """
        params = {"lat": lat, "lon": lon, "units": "metric", "lang": "ru", "cnt": cnt}
        r = self.make_request("data", "2.5", "forecast/daily", params)
        if isinstance(r, APIError):
            return r

        return DailyForecastResult.model_validate(r)

    def geocoding(self, q: str) -> Union[GeocodeResult, APIError]:
        r = self.make_request("geo", "1.0", "direct", {"q": q})
        if isinstance(r, APIError):
            return r

        if len(r) <= 0:
            raise APIError("not found", 400)

        if len(r) != 1:
            raise APIError(f"Select current City of: {', '.join([x['name'] for x in r])}", 400)
        result = r[0]
        result.pop('local_names', None)
        return GeocodeResult(lat=result['lat'], lon=result['lon'], country_name=result['country'],
                             city_name=result['name'])

    def make_request(self, t, v, method, data=None):
        # Почасовой и ежедневный прогнозы требуют платного хоста pro.openweathermap.org
        if method in ["forecast/hourly", "forecast/daily"]:
            base_host = "pro.openweathermap.org"
        else:
            base_host = "api.openweathermap.org"

        r = f'http://{base_host}/{t}/{v}/{method}'
        if data is None:
            data = {}
        data.update({'appid': self.token, 'lang': "ru"})

        result = requests.get(r, params=data)
        if result.status_code == 200:
            return result.json()
        else:
            try:
                err_data = result.json()
            except Exception:
                err_data = None
            return APIError(result.text, result.status_code, err_data)

    def get_hourly_forecast_for_day(
            self,
            lat: float,
            lon: float,
            day: str,
            timezone_name: str = "Europe/Moscow",
    ) -> HourlyForecastResult | APIError:
        try:
            target_date = date.fromisoformat(day)
        except ValueError:
            return APIError(
                "Invalid date. Expected YYYY-MM-DD",
                400,
                {"day": day},
            )

        # OpenWeather предоставляет до 96 часов прогноза,
        # начиная с текущего времени.
        result = self.get_hourly_forecast(lat, lon, cnt=96)

        if isinstance(result, APIError):
            return result

        tz = ZoneInfo(timezone_name)

        items = [
            item
            for item in result.list
            if datetime.fromtimestamp(item.dt, tz=tz).date() == target_date
        ]

        if not items:
            return APIError(
                "No forecast available for this date",
                404,
                {"day": day},
            )

        return HourlyForecastResult(
            cnt=len(items),
            list=items,
        )


class WeatherModule:
    name = "weather"

    def __init__(self, config):
        self.open_weather = OpenWeather(config.open_weather_key)
        self.open_meteo = OpenMeteo()

    @staticmethod
    def _average_weather(
            results: list[WeatherResult],
    ) -> WeatherResult:
        if not results:
            raise ValueError("Cannot average an empty result list")

        def avg(values):
            return ceil(mean(values))

        main = MainWeatherData(
            temp=avg([r.main.temp for r in results]),
            feels_like=avg([r.main.feels_like for r in results]),
            pressure=round(avg([
                r.main.pressure for r in results
                if r.main.pressure is not None
            ])) if any(
                r.main.pressure is not None for r in results
            ) else 0,
            humidity=round(avg([
                r.main.humidity for r in results
            ])),
        )

        wind = WindData(
            speed=avg([r.wind.speed for r in results])
        )

        # Для текстового состояния используем наиболее частое
        # описание от провайдеров. Не усредняем коды погоды.
        descriptions = [
            r.weather[0]
            for r in results
            if r.weather
        ]

        if descriptions:
            counts = Counter(
                (item.main, item.description)
                for item in descriptions
            )
            best_key = counts.most_common(1)[0][0]
            condition = WeatherDescription(
                main=best_key[0],
                description=best_key[1],
            )
        else:
            condition = WeatherDescription(
                main="Unknown",
                description="Unknown",
            )

        return WeatherResult(
            main=main,
            weather=[condition],
            wind=wind,
        )

    def get_average_day_weather(
            self,
            lat: float,
            lon: float,
            day: str,
            timezone_name: str = "Europe/Moscow",
    ) -> WeatherResult | APIError:
        """
        Возвращает среднюю погоду за выбранный местный день.
        day: YYYY-MM-DD
        """

        try:
            date.fromisoformat(day)
        except ValueError:
            return APIError(
                "Invalid date. Expected YYYY-MM-DD",
                400,
                {"day": day},
            )

        providers = (
            ("OpenWeather", self.open_weather),
            ("Open-Meteo", self.open_meteo),
        )

        daily_results = []
        errors = {}

        for name, provider in providers:
            try:
                # Получаем почасовой прогноз за выбранный день.
                # Этот метод должен поддерживать дату и часовой пояс.
                result = provider.get_hourly_forecast_for_day(
                    lat=lat,
                    lon=lon,
                    day=day,
                    timezone_name=timezone_name,
                )

                if isinstance(result, APIError):
                    errors[name] = str(result)
                    continue

                if not result.list:
                    errors[name] = "No hourly data for selected day"
                    continue

                items = result.list

                def avg(values):
                    return mean(values) if values else 0

                pressure_values = [
                    item.main.pressure
                    for item in items
                    if item.main.pressure is not None
                ]

                main = MainWeatherData(
                    temp=avg([item.main.temp for item in items]),
                    feels_like=avg([
                        item.main.feels_like for item in items
                    ]),
                    pressure=round(avg(pressure_values))
                    if pressure_values else 0,
                    humidity=round(avg([
                        item.main.humidity for item in items
                    ])),
                )

                wind = WindData(
                    speed=avg([item.wind.speed for item in items])
                )

                descriptions = [
                    item.weather[0]
                    for item in items
                    if item.weather
                ]

                if descriptions:
                    counts = Counter(
                        (item.main, item.description)
                        for item in descriptions
                    )
                    best = counts.most_common(1)[0][0]
                    condition = WeatherDescription(
                        main=best[0],
                        description=best[1],
                    )
                else:
                    condition = WeatherDescription(
                        main="Unknown",
                        description="Unknown",
                    )

                daily_results.append(
                    WeatherResult(
                        main=main,
                        weather=[condition],
                        wind=wind,
                    )
                )

            except Exception as exc:
                errors[name] = str(exc)

        if not daily_results:
            return APIError(
                "All weather providers failed",
                502,
                errors,
            )

        # Усредняем дневные значения между провайдерами.
        return self._average_weather(daily_results)

    def get_day_forecast(
            self,
            lat: float,
            lon: float,
            day: str,
    ):
        """
        Почасовая погода за выбранную дату (YYYY-MM-DD).

        Возвращает HourlyForecastResult.
        Время трактуется как UTC.
        """
        try:
            selected_date = date.fromisoformat(day)
        except (TypeError, ValueError):
            return APIError(
                "Invalid date. Expected YYYY-MM-DD",
                400,
            )

        # Получаем прогнозный диапазон от обоих провайдеров.
        providers = (
            ("OpenWeather", self.open_weather),
            ("Open-Meteo", self.open_meteo),
        )

        forecasts = []
        errors = {}

        for name, provider in providers:
            try:
                if name == "OpenWeather":
                    result = provider.get_hourly_forecast(
                        lat, lon, cnt=96
                    )
                else:
                    result = provider.get_hourly_forecast(
                        lat, lon, cnt=168
                    )

                if isinstance(result, APIError):
                    errors[name] = str(result)
                else:
                    forecasts.append(result)

            except Exception as exc:
                errors[name] = str(exc)

        if not forecasts:
            return APIError(
                "All weather providers failed",
                502,
                errors,
            )

        # Выбираем все прогнозы, попадающие в указанную дату UTC.
        by_timestamp = {}

        for forecast in forecasts:
            for item in forecast.list:
                item_date = datetime.fromtimestamp(
                    item.dt, tz=timezone.utc
                ).date()

                if item_date == selected_date:
                    by_timestamp.setdefault(item.dt, []).append(item)

        if not by_timestamp:
            return APIError(
                "No hourly forecast available for this date",
                404,
                {
                    "date": day,
                    "provider_errors": errors,
                },
            )

        merged = []

        for timestamp in sorted(by_timestamp):
            items = by_timestamp[timestamp]

            averaged = self._average_weather([
                WeatherResult(
                    main=item.main,
                    weather=item.weather,
                    wind=item.wind,
                )
                for item in items
            ])

            merged.append(
                HourlyForecastItem(
                    dt=timestamp,
                    main=averaged.main,
                    weather=averaged.weather,
                    wind=averaged.wind,
                    dt_txt=datetime.fromtimestamp(
                        timestamp,
                        tz=timezone.utc,
                    ).isoformat(),
                )
            )

        return HourlyForecastResult(
            cnt=len(merged),
            list=merged,
        )

    from typing import Optional

    from langchain_core.tools import StructuredTool

    @staticmethod
    def is_enabled(config) -> bool:
        return config.enable_weather

    def prompt_block(self) -> str:
        return """
## WeatherModule

- Для текущей погоды используй get_weather.
- Для почасового прогноза на конкретную дату используй get_day_forecast.
- Для прогноза на ближайшие часы используй get_hourly.
- Если координаты места неизвестны, сначала вызови geocoding,
  затем используй полученные lat и lon.
- get_day_forecast принимает day в формате YYYY-MM-DD.
  Дата интерпретируется в UTC.
- Для относительных дат («сегодня», «завтра» и т. д.) определи
  конкретную дату перед вызовом инструмента.
- Не выдумывай погодные данные. Если прогноз недоступен или
  инструмент вернул ошибку, сообщи об этом пользователю.
"""

    def get_tools(self) -> list[StructuredTool]:
        return [
            StructuredTool.from_function(
                func=self.open_weather.geocoding,
                name="geocoding",
                description=(
                    "Найти координаты города или населённого пункта по названию. "
                    "Используй, когда пользователь называет город, страну или "
                    "место, но координаты неизвестны. Передавай название в q, "
                    "например 'Helsinki, Finland'. Возвращает широту, долготу, "
                    "название города и страны. Если инструмент сообщает, что "
                    "нужно выбрать город, уточни у пользователя местоположение. "
                    "После успешного геокодирования используй полученные lat и lon "
                    "в инструментах прогноза."
                ),
            ),
            StructuredTool.from_function(
                func=self.get_weather,
                name="get_weather",
                description=(
                    "Получить текущую погоду по координатам либо погоду за дату, "
                    "если параметр day поддерживается и передан. Используй для "
                    "вопросов о погоде сейчас. Если пользователь указал дату, "
                    "передавай её в day в формате YYYY-MM-DD. Для почасового "
                    "прогноза за конкретный день используй get_day_forecast. "
                    "Если известен только город, сначала вызови geocoding."
                ),
            ),
            StructuredTool.from_function(
                func=self.get_day_forecast,
                name="get_day_forecast",
                description=(
                    "Получить почасовой прогноз погоды за конкретную дату UTC. "
                    "Обязательные параметры: lat (широта), lon (долгота), "
                    "day (дата в формате YYYY-MM-DD). Используй, когда пользователь "
                    "спрашивает о погоде в определённый день, например завтра "
                    "или 2026-10-20. Для относительных дат вычисли календарную "
                    "дату и передай её как YYYY-MM-DD. Возвращает почасовые "
                    "данные температуры, ощущаемой температуры, давления, "
                    "влажности, погодных условий и ветра. Прогноз может быть "
                    "недоступен для слишком далёкой даты. Если известен только "
                    "город, сначала вызови geocoding."
                ),
            ),
            StructuredTool.from_function(
                func=self.get_hourly,
                name="get_hourly",
                description=(
                    "Получить почасовой прогноз на заданное количество часов "
                    "от текущего времени по координатам. Используй, когда "
                    "пользователь спрашивает о погоде в ближайшие часы или "
                    "её изменении в течение дня. Если пользователь просит "
                    "прогноз за конкретную календарную дату, используй "
                    "get_day_forecast. Если известен только город, сначала "
                    "вызови geocoding."
                ),
            ),
        ]

    def get_weather(
            self,
            lat: float,
            lon: float,
            day: Optional[str] = None,
    ) -> WeatherResult | APIError:

        if day is not None:
            return self.get_average_day_weather(
                lat=lat,
                lon=lon,
                day=day,
                timezone_name="Europe/Moscow",
            )

        results = []
        errors = {}

        for name, provider in (
                ("OpenWeather", self.open_weather),
                ("Open-Meteo", self.open_meteo),
        ):
            try:
                result = provider.get_weather(lat, lon)

                if isinstance(result, APIError):
                    errors[name] = str(result)
                else:
                    results.append(result)

            except Exception as exc:
                errors[name] = str(exc)

        if not results:
            return APIError(
                "All weather providers failed",
                502,
                errors,
            )

        return self._average_weather(results)

    def get_hourly(self, lat: float, lon: float, hours: int = 24):
        if not 1 <= hours <= 168:
            return APIError(
                "hours must be between 1 and 168",
                400,
            )

        providers = (
            ("OpenWeather", self.open_weather),
            ("Open-Meteo", self.open_meteo),
        )

        forecasts = []
        errors = {}

        for name, provider in providers:
            try:
                # Запрашиваем максимум доступных часов,
                # чтобы после фильтрации хватило данных.
                result = provider.get_hourly_forecast(
                    lat, lon, cnt=min(hours + 24, 168)
                )

                if isinstance(result, APIError):
                    errors[name] = str(result)
                else:
                    forecasts.append(result)

            except Exception as exc:
                errors[name] = str(exc)

        if not forecasts:
            return APIError(
                "All hourly forecast providers failed",
                502,
                errors,
            )

        # Объединяем прогнозы по Unix timestamp.
        by_time = {}

        for forecast in forecasts:
            for item in forecast.list:
                by_time.setdefault(item.dt, []).append(item)

        # Текущий час в UTC: начало этого часа.
        now = datetime.now(timezone.utc)
        current_hour = now.replace(
            minute=0, second=0, microsecond=0
        ).timestamp()

        # Оставляем текущий час и будущие часы.
        timestamps = [
                         ts for ts in sorted(by_time)
                         if ts >= current_hour
                     ][:hours]

        merged = []

        for timestamp in timestamps:
            items = by_time[timestamp]
            main = MainWeatherData(
                temp=ceil(mean([x.main.temp for x in items])),
                feels_like=ceil(mean([
                    x.main.feels_like for x in items
                ])),
                pressure=round(mean([
                    x.main.pressure for x in items
                    if x.main.pressure is not None
                ])) if any(
                    x.main.pressure is not None for x in items
                ) else 0,
                humidity=round(mean([
                    x.main.humidity for x in items
                ])),
            )

            wind = WindData(
                speed=mean([x.wind.speed for x in items])
            )

            descriptions = [
                x.weather[0] for x in items if x.weather
            ]

            if descriptions:
                best = Counter(
                    (x.main, x.description)
                    for x in descriptions
                ).most_common(1)[0][0]

                condition = WeatherDescription(
                    main=best[0],
                    description=best[1],
                )
            else:
                condition = WeatherDescription(
                    main="Unknown",
                    description="Unknown",
                )

            merged.append(
                HourlyForecastItem(
                    dt=timestamp,
                    main=main,
                    weather=[condition],
                    wind=wind,
                    dt_txt=datetime.fromtimestamp(
                        timestamp, tz=timezone.utc
                    ).isoformat(),
                )
            )

        return HourlyForecastResult(
            cnt=len(merged),
            list=merged,
        )

    def get_daily(self, lat: float, lon: float, days: int = 16):
        # Пока сохраняем прежний контракт OpenWeather.
        # Open-Meteo daily нужно отдельно сопоставить с DailyTemperature:
        # day/night/morn/eve нельзя честно заполнить одними
        # daily min/max/mean без определения правил агрегации.
        return self.open_weather.get_daily_forecast(
            lat, lon, cnt=days
        )


if __name__ == "__main__":

    w = WeatherModule(
        openweather_token="c2bbe69943cc808a404b454508b675f4"
    )

    current = w.get_weather(59.938732, 30.316229)

    if isinstance(current, APIError):
        print("Ошибка:", current)
    else:
        print("Средняя температура:", current.main.temp)
        print("Ощущается как:", current.main.feels_like)
        print("Влажность:", current.main.humidity)
        print("Ветер:", current.wind.speed)
        print("Состояние:", current.condition_text)

    # Текущая погода

    # Средняя погода за выбранный день
    current = w.get_weather(
        55.7558,
        37.6173,
        day="2026-10-20",
    )

    if isinstance(current, APIError):
        print("Ошибка:", current)
    else:
        print("Средняя температура:", current.main.temp)
        print("Ощущается как:", current.main.feels_like)
        print("Влажность:", current.main.humidity)
        print("Ветер:", current.wind.speed)
        print("Состояние:", current.condition_text)

    hourly = w.get_hourly(59.938732, 30.316229)

    if isinstance(hourly, APIError):
        print("Ошибка прогноза:", hourly)
    else:
        for hour in hourly.list:
            print(
                hour.dt_txt,
                hour.main.temp,
                hour.condition_text,
            )
    #
    # forecast = w.get_day_forecast(
    #     59.938732,
    #     30.316229,
    #     "2026-10-15",
    # )
    #
    # if isinstance(forecast, APIError):
    #     print("Ошибка:", forecast)
    # else:
    #     for hour in forecast.list:
    #         print(
    #             f"{hour.dt_txt} | "
    #             f"{hour.main.temp:.1f}°C | "
    #             f"Ощущается: {hour.main.feels_like:.1f}°C | "
    #             f"Влажность: {hour.main.humidity}% | "
    #             f"Ветер: {hour.wind.speed:.1f} м/с | "
    #             f"{hour.condition_text}"
    #         )

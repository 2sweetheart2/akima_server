import time
from datetime import datetime, timezone
from typing import Union
from zoneinfo import ZoneInfo

import requests

from modules.weather.objects import *


class OpenMeteo:
    BASE_URL = "https://api.open-meteo.com/v1/forecast"

    def __init__(self, timeout: float = 10.0):
        self.timeout = timeout
        self.session = requests.Session()

    @staticmethod
    def _description(code: int) -> WeatherDescription:
        # WMO Weather interpretation codes
        codes = {
            0: ("Clear", "ясно"),
            1: ("Clear", "преимущественно ясно"),
            2: ("Clouds", "переменная облачность"),
            3: ("Clouds", "пасмурно"),
            45: ("Fog", "туман"),
            48: ("Fog", "изморозь"),
            51: ("Drizzle", "слабая морось"),
            53: ("Drizzle", "умеренная морось"),
            55: ("Drizzle", "сильная морось"),
            56: ("Drizzle", "слабая ледяная морось"),
            57: ("Drizzle", "сильная ледяная морось"),
            61: ("Rain", "небольшой дождь"),
            63: ("Rain", "умеренный дождь"),
            65: ("Rain", "сильный дождь"),
            66: ("Rain", "слабый ледяной дождь"),
            67: ("Rain", "сильный ледяной дождь"),
            71: ("Snow", "небольшой снег"),
            73: ("Snow", "умеренный снег"),
            75: ("Snow", "сильный снег"),
            77: ("Snow", "снежная крупа"),
            80: ("Rain", "небольшой ливень"),
            81: ("Rain", "умеренный ливень"),
            82: ("Rain", "сильный ливень"),
            85: ("Snow", "слабый снежный ливень"),
            86: ("Snow", "сильный снежный ливень"),
            95: ("Thunderstorm", "гроза"),
            96: ("Thunderstorm", "гроза с небольшим градом"),
            99: ("Thunderstorm", "гроза с сильным градом"),
        }
        main, description = codes.get(
            code, ("Unknown", "неизвестные условия")
        )
        return WeatherDescription(
            main=main, description=description
        )

    def _request(self, params: dict):
        retries = 3

        for attempt in range(retries + 1):
            try:
                response = self.session.get(
                    self.BASE_URL,
                    params=params,
                    timeout=self.timeout,
                )

                if response.status_code == 200:
                    try:
                        return response.json()
                    except ValueError:
                        return APIError(
                            "Open-Meteo returned invalid JSON",
                            502,
                        )

                try:
                    data = response.json()
                except ValueError:
                    data = {"body": response.text[:1000]}

                retryable = response.status_code in (
                    429, 500, 502, 503, 504
                )

                if not retryable or attempt == retries:
                    return APIError(
                        "Open-Meteo request failed",
                        response.status_code,
                        data,
                    )

            except requests.RequestException as exc:
                if attempt == retries:
                    return APIError(
                        f"Open-Meteo network error: {exc}",
                        502,
                    )

            time.sleep(attempt + 1)

        return APIError("Open-Meteo request failed", 502)

    @staticmethod
    def _number(data: dict, key: str) -> Optional[float]:
        value = data.get(key)
        if value is None:
            return None
        return float(value)

    def get_weather(
            self, lat: float, lon: float
    ) -> Union[WeatherResult, APIError]:
        raw = self._request({
            "latitude": lat,
            "longitude": lon,
            "current": (
                "temperature_2m,apparent_temperature,"
                "relative_humidity_2m,wind_speed_10m,"
                "weather_code,pressure_msl"
            ),
            "temperature_unit": "celsius",
            "wind_speed_unit": "ms",
            "timezone": "UTC",
        })

        if isinstance(raw, APIError):
            return raw

        current = raw.get("current", {})

        try:
            temp = self._number(current, "temperature_2m")
            feels = self._number(current, "apparent_temperature")
            humidity = self._number(
                current, "relative_humidity_2m"
            )
            wind = self._number(current, "wind_speed_10m")
            pressure = self._number(current, "pressure_msl")
            code = current.get("weather_code")

            if any(v is None for v in (
                    temp, feels, humidity, wind, code
            )):
                return APIError(
                    "Open-Meteo response is missing required fields",
                    502,
                    {"current": current},
                )

            return WeatherResult(
                main=MainWeatherData(
                    temp=temp,
                    feels_like=feels,
                    pressure=(
                        round(pressure) if pressure is not None
                        else 0
                    ),
                    humidity=round(humidity),
                ),
                weather=[self._description(int(code))],
                wind=WindData(speed=wind),
            )

        except (ValueError, TypeError, KeyError) as exc:
            return APIError(
                f"Invalid Open-Meteo current data: {exc}",
                502,
                {"current": current},
            )

    @staticmethod
    def weather_code_to_description(code: int) -> str:
        descriptions = {
            0: "Ясно",
            1: "Преимущественно ясно",
            2: "Переменная облачность",
            3: "Пасмурно",
            45: "Туман",
            48: "Изморозь",
            51: "Лёгкая морось",
            53: "Умеренная морось",
            55: "Сильная морось",
            56: "Лёгкая ледяная морось",
            57: "Сильная ледяная морось",
            61: "Небольшой дождь",
            63: "Умеренный дождь",
            65: "Сильный дождь",
            66: "Лёгкий ледяной дождь",
            67: "Сильный ледяной дождь",
            71: "Небольшой снег",
            73: "Умеренный снег",
            75: "Сильный снег",
            77: "Снежные зёрна",
            80: "Небольшой ливень",
            81: "Умеренный ливень",
            82: "Сильный ливень",
            85: "Слабый снежный ливень",
            86: "Сильный снежный ливень",
            95: "Гроза",
            96: "Гроза с небольшим градом",
            99: "Гроза с сильным градом",
        }

        return descriptions.get(code, "Неизвестно")

    def get_hourly_forecast_for_day(
            self,
            lat: float,
            lon: float,
            day: str,
            timezone_name: str = "Europe/Moscow",
    ) -> HourlyForecastResult | APIError:
        params = {
            "latitude": lat,
            "longitude": lon,
            "hourly": (
                "temperature_2m,"
                "apparent_temperature,"
                "relative_humidity_2m,"
                "pressure_msl,"
                "wind_speed_10m,"
                "weather_code"
            ),
            "start_date": day,
            "end_date": day,
            "timezone": timezone_name,
        }

        try:
            response = requests.get(
                "https://api.open-meteo.com/v1/forecast",
                params=params,
                timeout=15,
            )
            response.raise_for_status()
            data = response.json()

            hourly = data.get("hourly", {})
            times = hourly.get("time", [])

            if not times:
                return APIError(
                    "No hourly data available for this date",
                    404,
                    data,
                )

            items = []

            for i, time_str in enumerate(times):
                dt = int(
                    datetime.fromisoformat(time_str)
                        .replace(tzinfo=ZoneInfo(timezone_name))
                        .timestamp()
                )

                code = hourly["weather_code"][i]
                description = self.weather_code_to_description(code)

                items.append(
                    HourlyForecastItem(
                        dt=dt,
                        main=MainWeatherData(
                            temp=hourly["temperature_2m"][i],
                            feels_like=hourly["apparent_temperature"][i],
                            pressure=(
                                round(hourly["pressure_msl"][i])
                                if hourly["pressure_msl"][i] is not None
                                else None
                            ),
                            humidity=hourly["relative_humidity_2m"][i],
                        ),
                        weather=[
                            WeatherDescription(
                                main=description,
                                description=description,
                            )
                        ],
                        wind=WindData(
                            speed=hourly["wind_speed_10m"][i]
                        ),
                        dt_txt=time_str,
                    )
                )

            return HourlyForecastResult(
                cnt=len(items),
                list=items,
            )

        except Exception as exc:
            return APIError(
                str(exc),
                502,
                {"provider": "Open-Meteo"},
            )

    def get_hourly_forecast(
            self, lat: float, lon: float, cnt: int = 24
    ) -> Union[HourlyForecastResult, APIError]:
        if cnt < 1:
            return APIError("cnt must be at least 1", 400)

        raw = self._request({
            "latitude": lat,
            "longitude": lon,
            "hourly": (
                "temperature_2m,apparent_temperature,"
                "relative_humidity_2m,wind_speed_10m,"
                "weather_code,pressure_msl"
            ),
            "forecast_days": 7,
            "temperature_unit": "celsius",
            "wind_speed_unit": "ms",
            "timeformat": "unixtime",
            "timezone": "UTC",
        })

        if isinstance(raw, APIError):
            return raw

        hourly = raw.get("hourly", {})
        times = hourly.get("time", [])

        try:
            forecast = []

            limit = min(cnt, len(times))

            for i in range(limit):
                values = {
                    key: hourly.get(key, [])
                    for key in (
                        "temperature_2m",
                        "apparent_temperature",
                        "relative_humidity_2m",
                        "wind_speed_10m",
                        "weather_code",
                        "pressure_msl",
                    )
                }

                # Не создаём частично заполненные прогнозы.
                if any(i >= len(arr) for arr in values.values()):
                    return APIError(
                        "Incomplete Open-Meteo hourly data",
                        502,
                    )

                temp = values["temperature_2m"][i]
                feels = values["apparent_temperature"][i]
                humidity = values["relative_humidity_2m"][i]
                wind = values["wind_speed_10m"][i]
                pressure = values["pressure_msl"][i]
                code = values["weather_code"][i]
                timestamp = int(times[i])

                if any(v is None for v in (
                        temp, feels, humidity, wind, code
                )):
                    return APIError(
                        "Null value in Open-Meteo hourly data",
                        502,
                    )

                dt_txt = datetime.fromtimestamp(
                    timestamp, tz=timezone.utc
                ).isoformat()

                forecast.append(
                    HourlyForecastItem(
                        dt=timestamp,
                        main=MainWeatherData(
                            temp=float(temp),
                            feels_like=float(feels),
                            pressure=(
                                round(float(pressure))
                                if pressure is not None else 0
                            ),
                            humidity=round(float(humidity)),
                        ),
                        weather=[
                            self._description(int(code))
                        ],
                        wind=WindData(speed=float(wind)),
                        dt_txt=dt_txt,
                    )
                )

            return HourlyForecastResult(
                cnt=len(forecast),
                list=forecast,
            )

        except (ValueError, TypeError, KeyError, IndexError) as exc:
            return APIError(
                f"Invalid Open-Meteo hourly data: {exc}",
                502,
            )

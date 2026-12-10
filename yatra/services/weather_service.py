"""Daily weather forecast from Open-Meteo (live). Only available up to 16 days ahead."""
from __future__ import annotations

from datetime import date, timedelta

from utils.errors import ToolError
from services.http_client import get_json

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
FORECAST_DAYS = 16


def today() -> date:
    """Today's date (a function so tests can fix it)."""
    return date.today()

# WMO weather interpretation codes (https://open-meteo.com/en/docs)
WMO = {
    0: "Clear sky", 1: "Mainly clear", 2: "Partly cloudy", 3: "Overcast", 45: "Fog", 48: "Rime fog",
    51: "Light drizzle", 53: "Drizzle", 55: "Heavy drizzle", 56: "Freezing drizzle", 57: "Freezing drizzle",
    61: "Light rain", 63: "Rain", 65: "Heavy rain", 66: "Freezing rain", 67: "Freezing rain",
    71: "Light snow", 73: "Snow", 75: "Heavy snow", 77: "Snow grains", 80: "Rain showers",
    81: "Rain showers", 82: "Violent rain showers", 85: "Snow showers", 86: "Snow showers",
    95: "Thunderstorm", 96: "Thunderstorm with hail", 99: "Thunderstorm with hail",
}
WET_CODES = {51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82, 95, 96, 99}


def forecast(lat: float, lon: float, start: date, end: date, today: date) -> dict:
    """Forecast for the days of [start, end] that fall inside the forecast window."""
    window_end = today + timedelta(days=FORECAST_DAYS - 1)
    first, last = max(start, today), min(end, window_end)
    if first > last:
        when = "in the past" if end < today else f"more than {FORECAST_DAYS} days ahead"
        return {"available": False, "days": [], "source": "Open-Meteo",
                "reason": f"Your dates are {when}; a forecast is only available for the next {FORECAST_DAYS} days."}
    data = get_json(FORECAST_URL, {
        "latitude": lat, "longitude": lon, "timezone": "auto",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
        "start_date": first.isoformat(), "end_date": last.isoformat(),
    }, allow_statuses=(400,))
    if data.get("error"):
        raise ToolError(f"Open-Meteo: {data.get('reason', 'error')}")
    daily = data.get("daily") or {}
    days = []
    for i, day in enumerate(daily.get("time", [])):
        code = (daily.get("weather_code") or [None])[i]
        rain = (daily.get("precipitation_probability_max") or [None])[i]
        days.append({
            "date": day,
            "code": code,
            "summary": WMO.get(code, "Unknown"),
            "tempMax": (daily.get("temperature_2m_max") or [None])[i],
            "tempMin": (daily.get("temperature_2m_min") or [None])[i],
            "rainChance": rain,
            # Rain matters for planning when it is likely, not merely possible.
            "wet": (rain is not None and rain >= 50) or (rain is None and code in WET_CODES),
        })
    partial = first > start or last < end
    return {"available": True, "days": days, "source": "Open-Meteo forecast (live)",
            "reason": "Forecast covers only part of your trip." if partial else None}

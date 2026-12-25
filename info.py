"""ELIX real-world info: live aircraft overhead and weather. Free public APIs, no keys.

These exist so Elix can answer "what's flying over us?" or "what's the weather?" with real data
instead of guessing. Location is the network's own approximate city (from its public IP) - never a
person's location, and never anyone else's.
"""
from __future__ import annotations

import math

import httpx

from pc import S, tool

_UA = {"User-Agent": "Elix/1.0 (personal assistant)"}


def _geo() -> tuple[float, float, str]:
    """Approximate location of THIS network, city-level, from its public IP."""
    d = httpx.get("https://ipinfo.io/json", timeout=6, headers=_UA).json()
    lat, lon = (float(x) for x in d.get("loc", "0,0").split(","))
    return lat, lon, d.get("city", "your area")


def _place(city: str) -> tuple[float, float, str] | None:
    g = httpx.get("https://geocoding-api.open-meteo.com/v1/search",
                  params={"name": city, "count": 1}, timeout=6, headers=_UA).json()
    if not g.get("results"):
        return None
    r = g["results"][0]
    return r["latitude"], r["longitude"], r["name"]


def _km(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371 * math.asin(math.sqrt(a))


WX = {0: "clear sky", 1: "mainly clear", 2: "partly cloudy", 3: "overcast", 45: "fog", 48: "freezing fog",
      51: "light drizzle", 53: "drizzle", 55: "heavy drizzle", 56: "freezing drizzle", 57: "freezing drizzle",
      61: "light rain", 63: "rain", 65: "heavy rain", 66: "freezing rain", 67: "freezing rain",
      71: "light snow", 73: "snow", 75: "heavy snow", 77: "snow grains", 80: "rain showers", 81: "rain showers",
      82: "violent rain showers", 85: "snow showers", 86: "heavy snow showers", 95: "thunderstorms",
      96: "thunderstorms with hail", 99: "severe thunderstorms with hail"}


@tool("Current weather and today's high/low for the user's location, or a named city if given.", {"city": S})
def weather(emit, city: str = "") -> str:
    where = _place(city) if city.strip() else _geo()
    if where is None:
        return f"I couldn't find a place called {city}, sir."
    lat, lon, place = where
    d = httpx.get("https://api.open-meteo.com/v1/forecast", timeout=8, headers=_UA, params={
        "latitude": lat, "longitude": lon, "timezone": "auto", "forecast_days": 1,
        "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m,relative_humidity_2m",
        "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max"}).json()
    cur, day = d["current"], d["daily"]
    cond = WX.get(cur["weather_code"], "unsettled")
    t, feels = round(cur["temperature_2m"]), round(cur["apparent_temperature"])
    hi, lo = round(day["temperature_2m_max"][0]), round(day["temperature_2m_min"][0])
    rain = day["precipitation_probability_max"][0] or 0
    emit(f"[weather] {place}: {t}C, {cond}, feels {feels}C, wind {round(cur['wind_speed_10m'])} km/h, "
         f"humidity {cur['relative_humidity_2m']}%")
    tail = f" Rain chance {rain} percent." if rain >= 20 else ""
    return f"In {place} it's {t} degrees and {cond}, feels like {feels}. Today's high is {hi}, low {lo}.{tail}"


@tool("Live aircraft currently flying over the user's area (or a named city). Real positions from a public "
      "flight network. This is public air-traffic data, not tracking any person.", {"city": S})
def flights_overhead(emit, city: str = "") -> str:
    where = _place(city) if city.strip() else _geo()
    if where is None:
        return f"I couldn't find a place called {city}, sir."
    lat, lon, place = where
    box = 1.0  # ~110 km each way
    try:
        r = httpx.get("https://opensky-network.org/api/states/all", timeout=14, headers=_UA,
                      params={"lamin": lat - box, "lamax": lat + box, "lomin": lon - box, "lomax": lon + box})
    except Exception:
        return "The live flight network isn't reachable right now, sir. Worth another try shortly."
    if r.status_code != 200:
        return "The flight network is rate-limiting me at the moment, sir. Give it a minute."
    rows = []
    for s in r.json().get("states") or []:
        callsign, country, lon_a, lat_a, on_ground = (s[1] or "").strip(), s[2], s[5], s[6], s[8]
        alt, vel = s[13] or s[7], s[9]
        if lat_a is None or lon_a is None or on_ground:
            continue
        rows.append((_km(lat, lon, lat_a, lon_a), callsign or "unknown", country or "?", alt or 0, vel or 0))
    rows.sort()
    for dist, cs, country, alt, vel in rows[:7]:
        emit(f"[air] {cs:<8} {round(dist):>3} km  alt {round(alt):>5} m  {round(vel * 3.6):>4} km/h  {country}")
    if not rows:
        return f"Clear skies over {place} right now, sir. Nothing in range."
    n = rows[0]
    return (f"{len(rows)} aircraft over {place}. The nearest is {n[1]}, about {round(n[0])} kilometres out "
            f"at {round(n[3])} metres, heading from {n[2]}.")

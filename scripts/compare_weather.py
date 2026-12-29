"""
Compara o clima e a busca de cidades da WeatherAPI.com com o Open-Meteo em 5 cidades do Brasil.
Só lê: não grava nada e não usa o banco. Gasta umas 15 chamadas da WeatherAPI.

    .venv-test/Scripts/python.exe scripts/compare_weather.py

A chave é pedida num prompt oculto e nunca aparece na tela.
"""
import asyncio
import getpass
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).parent.parent))
from app.services import weatherapi  # noqa: E402

CITIES = {"São Paulo": (-23.55, -46.63), "Goiânia": (-16.68, -49.25), "Manaus": (-3.12, -60.02),
          "Recife": (-8.05, -34.88), "Porto Alegre": (-30.03, -51.23)}
SEARCHES = ["São Paulo", "Sao Paulo", "Goiânia", "Campinas", "Florianópolis", "Ribeirão Preto"]
FIELDS = [("temperatura", "temperature", "temperature_2m"), ("umidade", "humidity", "relative_humidity_2m"),
          ("vento km/h", "wind_speed", "wind_speed_10m"), ("código WMO", "weather_code", "weather_code"),
          ("máxima", "temp_max", "temperature_2m_max"), ("mínima", "temp_min", "temperature_2m_min"),
          ("chuva %", "precipitation_probability_max", "precipitation_probability_max"),
          ("fuso (s)", "utc_offset_seconds", "utc_offset_seconds")]


async def open_meteo(client: httpx.AsyncClient, lat: float, lon: float) -> dict:
    data = (await client.get("https://api.open-meteo.com/v1/forecast", params={
        "latitude": lat, "longitude": lon, "forecast_days": 1, "timezone": "auto",
        "current": "temperature_2m,relative_humidity_2m,wind_speed_10m,weather_code",
        "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max"})).json()
    return {**data["current"], **{k: v[0] for k, v in data["daily"].items()}, "utc_offset_seconds": data["utc_offset_seconds"]}


async def main(key: str) -> None:
    async with httpx.AsyncClient(timeout=10) as client:
        for city, (lat, lon) in CITIES.items():
            print(f"\n{city}\n  {'':14}{'WeatherAPI':>12}{'Open-Meteo':>12}")
            try:
                new, old = await weatherapi.forecast(key, lat, lon), await open_meteo(client, lat, lon)
            except weatherapi.WeatherApiError as exc:
                print(f"  {exc}")
                continue
            except Exception as exc:
                print(f"  Open-Meteo falhou ({type(exc).__name__})")
                continue
            for label, a, b in FIELDS:
                print(f"  {label:14}{str(new.get(a)):>12}{str(old.get(b)):>12}")
            print(f"  condição: {new['weather_description']}")
    print("\nBusca de cidades na WeatherAPI")
    for text in SEARCHES:
        try:
            found = await weatherapi.search(key, text)
        except weatherapi.WeatherApiError as exc:
            print(f"  {text}: {exc}")
            continue
        print(f"  {text}: " + ("; ".join(f"{p['name']}, {p['admin1']}, {p['country']}" for p in found[:4]) or "nada"))


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="replace")
    typed = getpass.getpass("WEATHERAPI_KEY (não aparece ao digitar): ").strip()
    if not typed:
        sys.exit("Chave vazia.")
    asyncio.run(main(typed))

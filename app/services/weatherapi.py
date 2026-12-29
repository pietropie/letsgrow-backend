"""
Clima e busca de cidades pela WeatherAPI.com (UX item 37), no formato do contrato do app.

O plano grátis permite uso comercial, até 100 mil chamadas por mês; ao passar, a API para até o dia 1º.
Docs: https://www.weatherapi.com/docs/  ·  Limite de cache pelos termos: 60 min (atual) e 24 h (previsão).

A CHAVE VAI NA URL. Por isso este módulo nunca registra a URL, o texto da resposta nem a exceção do
httpx (as três podem trazê-la), só o tipo do erro e o código da WeatherAPI.
"""
from __future__ import annotations

import logging
import time
import unicodedata
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import httpx

logger = logging.getLogger(__name__)
# O httpx registra a URL inteira de cada pedido em INFO, e o httpcore, detalhes em DEBUG.
for _name in ("httpx", "httpcore"):
    logging.getLogger(_name).setLevel(logging.WARNING)

BASE_URL = "https://api.weatherapi.com/v1"
NAME = "WeatherAPI.com"
KEY_PAUSE_S = 300       # chave recusada ou cota esgotada: não insiste a cada pedido
RATE_PAUSE_S = 2        # limite por segundo: o Retry-After deles é de 1 s
NO_LOCATION = 1006
UNKNOWN_CODE = 100      # fora da tabela WMO (0–99): as telas não o tratam como céu limpo
UNKNOWN_TEXT = "Condição desconhecida"

_paused_until = 0.0

_BLOCKED = {
    1002: "chave ausente", 2006: "chave inválida", 2007: "cota do mês esgotada", 2008: "chave desativada",
    2009: "plano sem acesso ao recurso", 2010: "chave não liberada para este servidor",
    2011: "limite mensal definido no painel atingido",
}


class WeatherApiError(Exception):
    """Sem detalhes do pedido: a mensagem pode ir para o log."""
    def __init__(self, message: str, *, timeout: bool = False):
        super().__init__(message)
        self.timeout = timeout


# Lista oficial inteira (docs/weather_conditions.json, 2026-12-29): código -> (WMO do contrato, texto).
# Poeira, fumaça e areia não têm par nos códigos que o app conhece: usam 45 (visibilidade reduzida) com texto próprio.
CONDITIONS: dict[int, tuple[int, str]] = {
    1000: (0, "Céu limpo"), 1003: (2, "Parcialmente nublado"), 1006: (3, "Nublado"), 1009: (3, "Encoberto"),
    1012: (45, "Névoa seca"), 1015: (45, "Névoa de poeira"), 1018: (45, "Poeira levantada pelo vento"),
    1021: (45, "Tempestade de poeira"), 1024: (45, "Tempestade de areia"), 1027: (45, "Tempestade de areia forte"),
    1030: (45, "Névoa"), 1033: (45, "Fumaça"), 1036: (45, "Névoa com fumaça"), 1039: (45, "Poluição no ar"),
    1042: (45, "Poluição forte no ar"), 1045: (45, "Poeira do Saara"), 1048: (45, "Poeira"),
    1063: (80, "Possível chuva isolada"), 1066: (85, "Possível neve isolada"),
    1069: (66, "Possível chuva com neve"), 1072: (56, "Possível garoa congelante"), 1087: (95, "Possível trovoada"),
    1114: (73, "Neve com vento"), 1117: (75, "Nevasca"), 1135: (45, "Nevoeiro"), 1147: (48, "Nevoeiro com gelo"),
    1150: (51, "Garoa leve isolada"), 1153: (51, "Garoa leve"), 1168: (56, "Garoa congelante"),
    1171: (57, "Garoa congelante forte"), 1180: (61, "Chuva leve isolada"), 1183: (61, "Chuva leve"),
    1186: (63, "Chuva moderada às vezes"), 1189: (63, "Chuva moderada"), 1192: (65, "Chuva forte às vezes"),
    1195: (65, "Chuva forte"), 1198: (66, "Chuva congelante leve"), 1201: (67, "Chuva congelante forte"),
    1204: (66, "Chuva com neve leve"), 1207: (67, "Chuva com neve forte"), 1210: (71, "Neve leve isolada"),
    1213: (71, "Neve leve"), 1216: (73, "Neve moderada isolada"), 1219: (73, "Neve moderada"),
    1222: (75, "Neve forte isolada"), 1225: (75, "Neve forte"), 1237: (77, "Grãos de gelo"),
    1240: (80, "Pancadas de chuva leves"), 1243: (81, "Pancadas de chuva moderadas ou fortes"),
    1246: (82, "Pancadas de chuva torrenciais"), 1249: (66, "Pancadas leves de chuva com neve"),
    1252: (67, "Pancadas fortes de chuva com neve"), 1255: (85, "Pancadas de neve leves"),
    1258: (86, "Pancadas de neve fortes"), 1261: (77, "Pancadas leves de grãos de gelo"),
    1264: (77, "Pancadas fortes de grãos de gelo"), 1273: (95, "Chuva leve com trovoadas"),
    1276: (95, "Chuva forte com trovoadas"), 1279: (95, "Neve leve com trovoadas"),
    1282: (95, "Neve forte com trovoadas"),
}


async def _get(path: str, key: str, params: dict, timeout: float):
    global _paused_until
    if time.monotonic() < _paused_until:
        raise WeatherApiError("WeatherAPI em pausa após recusa")
    failure = None
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.get(f"{BASE_URL}/{path}", params={"key": key, **params})
        status = resp.status_code
        try:
            data = resp.json()
        except ValueError:
            data = None
    except httpx.TimeoutException:
        failure = WeatherApiError("WeatherAPI não respondeu a tempo", timeout=True)
    except Exception as exc:
        failure = WeatherApiError(f"Falha de rede na WeatherAPI ({type(exc).__name__})")
    if failure:  # fora do except: a exceção do httpx, que carrega a URL, não segue encadeada
        raise failure
    if status == 200 and data is not None:
        return data

    error = data.get("error") if isinstance(data, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    code = code if isinstance(code, int) else None
    if status == 400 and code == NO_LOCATION:
        return None
    if status in (401, 403) or code in _BLOCKED:
        _paused_until = time.monotonic() + KEY_PAUSE_S
        reason = _BLOCKED.get(code, "acesso recusado")
        raise WeatherApiError(f"WeatherAPI recusou WEATHERAPI_KEY: {reason} (HTTP {status}, código {code}). "
                              f"Nova tentativa em {KEY_PAUSE_S // 60} min")
    if status == 429:
        _paused_until = time.monotonic() + RATE_PAUSE_S
    raise WeatherApiError(f"WeatherAPI respondeu HTTP {status}, código {code}")


# ─── Clima ───────────────────────────────────────────────────────────────────

def _offset_seconds(location: dict) -> int | None:
    """A resposta não traz o deslocamento: sai do fuso IANA ou, sem ele, da hora local menos a UTC."""
    epoch = location.get("localtime_epoch")
    if not isinstance(epoch, (int, float)):
        return None
    try:
        return int(datetime.fromtimestamp(epoch, ZoneInfo(location["tz_id"])).utcoffset().total_seconds())
    except Exception:  # fuso ausente ou desconhecido neste servidor
        pass
    try:
        local = datetime.strptime(location["localtime"], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
    except (KeyError, TypeError, ValueError):
        return None
    return round((local.timestamp() - epoch) / 900) * 900  # os fusos andam de 15 em 15 minutos


def _rounded(value) -> float | None:
    return round(float(value), 1) if value is not None else None


def parse_forecast(data: dict) -> dict:
    """forecast.json -> campos do WeatherResponse. Sem temperatura ou umidade, levanta erro (nunca 0 °C)."""
    try:
        location, current = data["location"], data["current"]
        today = str(location.get("localtime") or "")[:10]
        days = (data.get("forecast") or {}).get("forecastday") or []
        # máxima, mínima e chuva só do dia local do lugar
        day = next((d.get("day") or {} for d in days if d.get("date") == today), {})
        code, text = CONDITIONS.get((current.get("condition") or {}).get("code"), (UNKNOWN_CODE, UNKNOWN_TEXT))
        chances = [int(day[k]) for k in ("daily_chance_of_rain", "daily_chance_of_snow") if day.get(k) is not None]
        temperature = _rounded(float(current["temp_c"]))
        return {
            "temperature": temperature,
            "feels_like": _rounded(current.get("feelslike_c", temperature)),
            "humidity": int(current["humidity"]),
            "uv_index": _rounded(current.get("uv") or 0),
            "wind_speed": _rounded(current.get("wind_kph") or 0),
            "weather_code": code,
            "weather_description": text,
            "is_day": bool(current.get("is_day", 1)),
            "temp_max": _rounded(day.get("maxtemp_c")),
            "temp_min": _rounded(day.get("mintemp_c")),
            "precipitation_probability_max": max(chances) if chances else None,
            "timezone": location.get("tz_id"),
            "utc_offset_seconds": _offset_seconds(location),
        }
    except (KeyError, TypeError, ValueError, AttributeError):
        pass
    raise WeatherApiError("Resposta da WeatherAPI fora do formato esperado")


async def forecast(key: str, lat: float, lon: float) -> dict:
    data = await _get("forecast.json", key, {"q": f"{lat:.2f},{lon:.2f}", "days": 1, "aqi": "no", "alerts": "no"}, 8.0)
    if data is None:
        raise WeatherApiError("WeatherAPI não conhece esta coordenada")
    return parse_forecast(data)


# ─── Cidades ─────────────────────────────────────────────────────────────────

def fold(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", text) if not unicodedata.combining(c)).casefold()


def _typed_accents(name: str, typed: str) -> str:
    """"Sao Paulo" vira "São Paulo" quando foi assim que a pessoa digitou; nunca inventa acento."""
    typed = unicodedata.normalize("NFC", typed)
    head = name[:len(typed)]
    if len(head) != len(typed) or fold(head) != fold(typed):
        return name
    return "".join(t.upper() if n.isupper() else t.lower() for n, t in zip(head, typed)) + name[len(typed):]


def parse_places(data, typed: str) -> list[dict]:
    """search.json -> itens com name, admin1, country, country_code, latitude e longitude."""
    places = []
    for item in data if isinstance(data, list) else []:
        if not isinstance(item, dict) or not item.get("name"):
            continue
        country = item.get("country") or None
        brazil = fold(country or "") in ("brazil", "brasil")
        places.append({
            "name": _typed_accents(str(item["name"]).strip(), typed), "admin1": item.get("region") or None,
            "country": "Brasil" if brazil else country, "country_code": "BR" if brazil else None,
            "latitude": item.get("lat"), "longitude": item.get("lon"),
        })
    return places


async def search(key: str, text: str) -> list[dict]:
    data = await _get("search.json", key, {"q": text}, 5.0)
    plain = "".join(c for c in unicodedata.normalize("NFD", text) if not unicodedata.combining(c))
    if not data and plain != text:  # a documentação não diz se a busca aceita acentos
        data = await _get("search.json", key, {"q": plain}, 5.0)
    return parse_places(data, text)

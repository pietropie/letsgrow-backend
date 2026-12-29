"""Clima pela WeatherAPI.com (item 37). Nada sai para a rede: o transporte do httpx é sempre simulado."""
import io
import logging
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import httpx

from app.api.v1 import weather
from app.config import settings
from app.services import bob_weather, weatherapi
from test_weather import FORECAST, WeatherTestCase

KEY = "chave-de-teste-123"
REAL_CLIENT = httpx.AsyncClient


def forecast(code=1003, localtime="2026-12-29 21:40", tz="America/Sao_Paulo", **current):
    epoch = int(datetime.strptime(localtime, "%Y-%m-%d %H:%M").replace(tzinfo=timezone(timedelta(hours=-3))).timestamp())
    return {
        "location": {"name": "Campinas", "region": "Sao Paulo", "country": "Brazil", "tz_id": tz,
                     "localtime_epoch": epoch, "localtime": localtime},
        "current": {"temp_c": 31.24, "feelslike_c": 33.0, "humidity": 45, "uv": 7.1, "wind_kph": 12.0, "is_day": 1,
                    "condition": {"text": "x", "code": code}, **current},
        "forecast": {"forecastday": [
            {"date": "2026-12-30", "day": {"maxtemp_c": 1, "mintemp_c": 1, "daily_chance_of_rain": 1}},
            {"date": "2026-12-29", "day": {"maxtemp_c": 32.46, "mintemp_c": 18.04, "daily_chance_of_rain": 20,
                                           "daily_chance_of_snow": 0}}]},
    }


PLACES = [
    {"id": 1, "name": "Sao Paulo", "region": "Sao Paulo", "country": "Brazil", "lat": -23.533, "lon": -46.617},
    {"id": 2, "name": "Sao Paulo de Olivenca", "region": "Amazonas", "country": "Brazil", "lat": -3.45, "lon": -68.95},
    {"id": 3, "name": "Campina", "region": "Prahova", "country": "Romania", "lat": 45.13, "lon": 25.73},
    {"id": 4, "name": "Sem coordenada", "region": "X", "country": "Brazil"},
]


class ApiBase(WeatherTestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(settings, "WEATHERAPI_KEY", KEY))
        self.enterContext(patch.object(weatherapi, "_paused_until", 0.0))
        self.requests, self.answer = [], (200, forecast())
        transport = httpx.MockTransport(self.reply)
        self.enterContext(patch.object(weatherapi.httpx, "AsyncClient",
                                       new=lambda **kw: REAL_CLIENT(transport=transport, **kw)))
        self.logs = io.StringIO()
        handler = logging.StreamHandler(self.logs)
        # "app" à parte: com o app.main importado, o log dele não chega ao raiz
        for log in (logging.getLogger(), logging.getLogger("app")):
            self.addCleanup(log.setLevel, log.level)
            self.addCleanup(log.removeHandler, handler)
            log.addHandler(handler)
            log.setLevel(logging.DEBUG)  # mesmo com tudo ligado, a chave não pode sair

    def reply(self, request):
        self.requests.append(request)
        answer = self.answer(request) if callable(self.answer) else self.answer
        status, body = answer
        return httpx.Response(status, text=body) if isinstance(body, str) else httpx.Response(status, json=body)

    def get(self, status=200, path="/weather", **params):
        response = self.client.get(path, params=params or {"lat": -22.90556, "lon": -47.06083})
        self.assertEqual(response.status_code, status, response.text)
        self.assertNotIn(KEY, response.text + str(response.headers))
        self.assertNotIn(KEY, self.logs.getvalue())
        self.assertNotIn(KEY, str(weather._cache) + str(weather._places_cache))
        return response.json()

    def places(self, q, status=200):
        return self.get(status, "/weather/places", q=q)


class ForecastTests(ApiBase):
    def test_same_contract_from_the_new_source(self):
        body = self.get()
        self.assertEqual({k: body[k] for k in body if k != "fetched_at"}, {
            "temperature": 31.2, "feels_like": 33.0, "humidity": 45, "uv_index": 7.1, "wind_speed": 12.0,
            "weather_code": 2, "weather_description": "Parcialmente nublado", "is_day": True,
            "temp_max": 32.5, "temp_min": 18.0, "precipitation_probability_max": 20,
            "timezone": "America/Sao_Paulo", "utc_offset_seconds": -10800, "provider": "weatherapi", "weather_tip": None})
        request = self.requests[0]
        self.assertEqual((request.url.host, request.url.path), ("api.weatherapi.com", "/v1/forecast.json"))
        self.assertEqual((request.url.params["key"], request.url.params["q"]), (KEY, "-22.91,-47.06"))
        self.open_meteo.assert_not_awaited()

    def test_without_the_key_everything_stays_on_open_meteo(self):
        for empty in ("", "  "):
            weather._cache.clear()
            with patch.object(settings, "WEATHERAPI_KEY", empty):
                self.assertEqual(self.get()["provider"], "open-meteo")
        self.assertEqual((self.requests, self.open_meteo.await_count), ([], 2))

    def test_every_official_condition_maps_to_a_known_wmo_code(self):
        self.assertEqual(len(weatherapi.CONDITIONS), 60)
        for code, (wmo, text) in weatherapi.CONDITIONS.items():
            self.assertIn(wmo, weather._WMO_DESCRIPTIONS, code)
            self.assertTrue(text)
        self.assertEqual([c for c, (wmo, _) in weatherapi.CONDITIONS.items() if wmo <= 1], [1000])

    def test_unknown_condition_is_not_clear_sky(self):
        for code in (4242, None):
            weather._cache.clear()
            self.answer = (200, forecast(code=code))
            body = self.get()
            self.assertEqual((body["weather_code"], body["weather_description"]), (100, "Condição desconhecida"))

    def test_offset_without_a_known_zone_comes_from_the_local_time(self):
        for tz in ("Lugar/Nenhum", None):
            weather._cache.clear()
            self.answer = (200, forecast(tz=tz))
            self.assertEqual(self.get()["utc_offset_seconds"], -10800)

    def test_no_forecast_for_the_local_day_leaves_max_and_min_empty(self):
        data = forecast()
        data["forecast"]["forecastday"].pop()
        self.answer = (200, data)
        body = self.get()
        self.assertEqual((body["temp_max"], body["temp_min"], body["precipitation_probability_max"]), (None, None, None))

    def test_incomplete_answers_are_an_error_and_never_zero_degrees(self):
        for data in ({}, [], "texto", forecast(temp_c=None), forecast(humidity=None)):
            with self.subTest(data=str(data)[:30]):
                self.answer = (200, data)
                self.get(502)
        self.assertEqual(weather._cache, {})

    def test_cache_lasts_30_minutes_and_ends_with_the_local_day(self):
        first = self.get()
        self.assertEqual(self.get()["fetched_at"], first["fetched_at"])
        self.assertEqual((len(self.requests), weather._CACHE_TTL), (1, 1800))
        self.assertLess(timedelta(seconds=weather._CACHE_TTL), bob_weather.MAX_WEATHER_AGE)
        cached = next(iter(weather._cache.values()))[1]
        late = datetime(2026, 12, 30, 2, 50, tzinfo=timezone.utc)  # 23h50 em Brasília
        cached = cached.model_copy(update={"fetched_at": late})
        self.assertTrue(weather._same_local_day(cached, late + timedelta(minutes=9)))
        self.assertFalse(weather._same_local_day(cached, late + timedelta(minutes=10)))
        key, (at, value) = next(iter(weather._cache.items()))
        weather._cache[key] = (at - 1801, value)
        self.get()
        self.assertEqual(len(self.requests), 2)

    def test_the_tip_names_the_real_source(self):
        for provider, title in (("weatherapi", "WeatherAPI.com · Campinas, SP"), ("open-meteo", "Open-Meteo · Campinas, SP")):
            source = bob_weather.weather_source(lat=-22.91, lon=-47.06, label="Campinas, SP", grow_id="g",
                                                fetched_at=datetime.now(timezone.utc), provider=provider)
            self.assertEqual((source["id"], source["title"]), (f"{provider}:-22.91,-47.06", title))


class FailureTests(ApiBase):
    def test_refused_key_or_quota_pauses_and_never_falls_back(self):
        for status, code, reason in ((401, 2006, "chave inválida"), (403, 2007, "cota do mês esgotada"),
                                     (403, 2008, "chave desativada"), (403, None, "acesso recusado")):
            with self.subTest(code=code), patch.object(weatherapi, "_paused_until", 0.0):
                self.requests.clear()
                self.answer = (status, {"error": {"code": code, "message": f"bad key {KEY}"}})
                self.assertEqual(self.get(502)["detail"], "Erro ao obter dados de clima.")
                self.assertIn(reason, self.logs.getvalue())
                self.get(502)
                self.places("Campinas", 502)
                self.assertEqual(len(self.requests), 1)
                self.answer = (200, forecast())
                weatherapi._paused_until = 0.0  # passada a pausa, volta sozinho
                self.get()
                weather._cache.clear()
        self.open_meteo.assert_not_awaited()

    def test_network_failures_keep_the_url_out_of_everything(self):
        for error, status in ((httpx.ReadTimeout, 504), (httpx.ConnectError, 502), (RuntimeError, 502)):
            def fail(request, error=error):
                raise error(f"falhou em {request.url}")
            self.answer = fail
            self.get(status)
            self.places("Campinas", status)
        self.assertIn("ConnectError", self.logs.getvalue())
        self.open_meteo.assert_not_awaited()

    def test_the_error_carries_no_request_behind_it(self):
        def fail(request):
            raise httpx.ConnectError(f"falhou em {request.url}")
        self.answer = fail
        with self.assertRaises(weatherapi.WeatherApiError) as caught:
            import asyncio
            asyncio.run(weatherapi.forecast(KEY, 1, 2))
        self.assertIsNone(caught.exception.__context__)
        self.assertIsNone(caught.exception.__cause__)

    def test_other_errors_do_not_echo_the_answer(self):
        for status, body in ((500, f"erro em ?key={KEY}"), (400, {"error": {"code": 9999, "message": KEY}}),
                             (429, {"error": {"code": 2012}}), (200, f"<html>{KEY}")):
            with patch.object(weatherapi, "_paused_until", 0.0):
                self.answer = (status, body)
                self.get(502)

    def test_httpx_info_log_would_leak_and_is_off(self):
        self.get()
        self.assertGreaterEqual(logging.getLogger("httpx").getEffectiveLevel(), logging.WARNING)
        self.assertNotIn("HTTP Request", "\n".join(l for l in self.logs.getvalue().splitlines() if "weatherapi.com" in l))


class PlaceTests(ApiBase):
    def test_labels_and_accents(self):
        self.answer = (200, PLACES)
        found = self.places("são paulo")
        self.assertEqual([(p["name"], p["admin1"], p["country"], p["label"]) for p in found], [
            ("São Paulo", "São Paulo", "Brasil", "São Paulo, SP"),
            ("São Paulo de Olivenca", "Amazonas", "Brasil", "São Paulo de Olivenca, AM"),
            ("Campina", "Prahova", "Romania", "Campina, Prahova")])
        self.assertEqual((found[0]["lat"], found[0]["lon"]), (-23.53, -46.62))
        self.assertEqual(self.requests[0].url.params["q"], "são paulo")

    def test_state_without_accent_becomes_the_short_label(self):
        self.answer = (200, [{"name": "Campinas", "region": "Sao Paulo", "country": "Brazil", "lat": -22.9, "lon": -47.08}])
        self.assertEqual(self.places("Campinas")[0]["label"], "Campinas, SP")

    def test_accents_are_never_invented(self):
        self.answer = (200, [{"name": "Goiania", "region": "Goias", "country": "Brazil", "lat": -16.68, "lon": -49.25}])
        self.assertEqual(self.places("goiania")[0]["label"], "Goiania, GO")
        self.assertEqual(self.places("Goiânia")[0]["label"], "Goiânia, GO")

    def test_an_empty_answer_with_accents_is_tried_again_without_them(self):
        self.answer = lambda r: (200, [] if "â" in r.url.params["q"] else [
            {"name": "Goiania", "region": "Goias", "country": "Brazil", "lat": -16.68, "lon": -49.25}])
        self.assertEqual(self.places("Goiânia")[0]["name"], "Goiânia")
        self.assertEqual([r.url.params["q"] for r in self.requests], ["Goiânia", "Goiania"])
        self.requests.clear()
        self.answer = (400, {"error": {"code": 1006, "message": "No matching location found."}})
        self.assertEqual(self.places("xyzxyz"), [])
        self.assertEqual(len(self.requests), 1)


class ScriptTests(ApiBase):
    def test_compare_script_prints_both_sources_and_never_the_key(self):
        import asyncio
        import importlib.util
        from pathlib import Path
        spec = importlib.util.spec_from_file_location(
            "compare_weather", Path(__file__).resolve().parents[1] / "scripts" / "compare_weather.py")
        script = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(script)

        def reply(request):
            if request.url.host == "api.open-meteo.com":
                return 200, FORECAST
            return (200, PLACES) if "search" in request.url.path else (200, forecast())
        self.answer = reply
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            asyncio.run(script.main(KEY))
        self.assertIn("31.2", out.getvalue())
        self.assertEqual(out.getvalue().count("Parcialmente nublado"), 5)
        self.assertNotIn(KEY, out.getvalue())


if __name__ == "__main__":
    unittest.main()

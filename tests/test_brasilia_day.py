"""O "hoje" e o dia dos registros são de Brasília nas regras, nos avisos e no texto que o Bobby lê."""
import unittest
import uuid
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import test_sem_api as sem
from app.api.v1 import ai, grows
from app.models.base import Base
from app.models.bob import BobRecommendation
from app.models.environment_reading import EnvironmentReading
from app.models.event import GrowEvent
from app.models.strain import Strain
from app.rag import prompts
from app.services import anomaly_detector, brazil_time, daily_brief, rag
from app.services.bob_rules import compute_bob_steps

run = sem.run
BRT = timezone(timedelta(hours=-3))
DAY = date(2026, 12, 10)
NIGHT = ((20, 59), (21, 0), (23, 59))  # às 21h já é outro dia em UTC


def at(day, hour, minute=0):
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=BRT).astimezone(timezone.utc)


class DayBase(sem.Base_):
    def setUp(self):
        super().setUp()
        Base.metadata.create_all(self.engine, tables=[Strain.__table__])
        self.plant.current_phase, self.plant.substrate = "veg", "solo"
        self.plant.germination_date = DAY - timedelta(days=30)
        self.grow.start_date = DAY - timedelta(days=30)
        self.session.commit()

    def clock(self, moment):
        """Congela o relógio de `brazil_today` neste instante, qualquer que seja o módulo que chama."""
        class Frozen(datetime):
            @classmethod
            def now(cls, tz=None):
                return moment.astimezone(tz) if tz else moment.replace(tzinfo=None)
        return patch.object(brazil_time, "datetime", Frozen)

    def water(self, *moments):
        self.session.query(GrowEvent).delete()
        self.session.add_all([GrowEvent(plant_id=self.plant.id, event_type="rega", event_date=m) for m in moments])
        self.session.commit()
        return self.session.query(GrowEvent).order_by(GrowEvent.event_date.desc()).all()


class RuleTests(DayBase):
    def test_watering_registered_at_night_is_never_minus_one_day(self):
        for hour, minute in NIGHT:
            with self.subTest(hour=hour, minute=minute):
                events = self.water(at(DAY, hour, minute))
                with self.clock(at(DAY, hour, minute)):
                    self.assertEqual(brazil_time.brazil_today(), DAY)
                    text = run(prompts.build_customer_context(self.db, self.owner.id))
                self.assertIn("ultima ha 0d", text)
                self.assertIn("- 10/12 [rega]", text)
                self.assertIn("veg - dia 30", text)
                steps = run(compute_bob_steps(self.plant, events, DAY + timedelta(days=11)))
                self.assertIn("days_since=11 > 10", " ".join(s.reason for s in steps))

    def test_interval_between_night_and_morning_counts_brasilia_days(self):
        self.water(at(DAY, 9), at(DAY - timedelta(days=3), 23, 59))
        with self.clock(at(DAY, 23, 59)):
            self.assertIn("intervalo medio 3.0d", run(prompts.build_customer_context(self.db, self.owner.id)))

    def test_anomaly_gap_starts_on_the_right_day(self):
        for hour, minute in NIGHT:
            with self.subTest(hour=hour, minute=minute):
                events = self.water(at(DAY, hour, minute))
                for days, expected in ((10, None), (11, 11)):
                    with self.clock(at(DAY + timedelta(days=days), hour, minute)):
                        found = run(anomaly_detector.check_and_save_anomaly(self.db, self.plant, events, self.owner.id))
                    self.assertEqual(found and found.details["days_since"], expected)
                self.session.rollback()

    def test_every_caller_passes_the_brasilia_day(self):
        seen = []

        async def spy(plant, events, today, **kwargs):
            seen.append(today)
            return []
        for hour, minute in NIGHT:
            with self.clock(at(DAY, hour, minute)), patch.object(ai, "compute_bob_steps", new=spy), \
                    patch.object(prompts, "compute_bob_steps", new=spy), patch.object(daily_brief, "compute_bob_steps", new=spy), \
                    patch("app.services.bob_rules.compute_bob_steps", new=spy):
                seen.clear()
                run(ai._recommendation(self.db, self.owner, self.plant))
                run(prompts.build_customer_context(self.db, self.owner.id))
                run(rag.generate_plant_tip(self.db, plant=self.plant, events=[]))
                run(daily_brief._load_plant_steps(self.db, self.plant, brazil_time.brazil_today()))
                self.assertEqual(seen, [DAY] * 4)

    def test_the_daily_brief_from_the_scheduler_uses_the_same_day(self):
        for hour, minute in NIGHT:
            moment = at(DAY, hour, minute)

            class Frozen(datetime):
                @classmethod
                def now(cls, tz=None):
                    return moment.astimezone(tz) if tz else moment.replace(tzinfo=None)
            load = AsyncMock(side_effect=RuntimeError("parar aqui"))
            with patch.object(daily_brief, "datetime", Frozen), patch.object(daily_brief, "_load_plant_steps", new=load), \
                    patch.object(daily_brief, "get_cached_brief", new=AsyncMock(return_value=None), create=True):
                with self.assertRaisesRegex(RuntimeError, "parar aqui"):
                    run(daily_brief.generate_daily_brief(self.db, self.owner.id))
            self.assertEqual(load.await_args.args[2], DAY)


class TextTests(DayBase):
    def test_grow_and_plant_context_dates_and_hours(self):
        self.grow.exhaust_power_pct, self.grow.exhaust_power_updated_at = 60, at(DAY, 23, 59)
        self.session.add(EnvironmentReading(grow_id=self.grow.id, user_id=self.owner.id, observed_at=at(DAY, 21, 5),
                                            temperature_c=24))
        self.session.commit()
        self.water(at(DAY, 23, 59))
        with self.clock(at(DAY, 23, 59)):
            grow = run(prompts.build_grow_context(self.db, self.grow))
            plant = run(prompts.build_plant_context(self.db, self.plant, self.grow))
        for text in (grow, plant):
            self.assertIn("60% em 10/12/2026", text)
            self.assertIn("- 10/12 21:05: 24 C", text)
            self.assertIn("- 10/12 [rega]", text)
        self.assertIn("Dias corridos: 30", grow)
        self.assertIn("(30 dias desde germinacao)", grow)
        self.assertIn("dia 30 desde germinacao", plant)

    def test_flowering_days_and_photo_prompt(self):
        self.plant.current_phase, self.plant.flip_date = "flower", DAY - timedelta(days=5)
        self.session.commit()
        event = SimpleNamespace(event_type="note", **{k: None for k in (
            "ppm", "ph_in", "ph_out", "temperature_c", "humidity_rh", "notes", "severity", "event_metadata",
            "water_volume_ml", "ec_out", "photo_keys")})
        with self.clock(at(DAY, 23, 59)):
            self.assertIn("floracao - 5 dias", run(prompts.build_customer_context(self.db, self.owner.id)))
            self.assertIn("5 dias de flora", rag._build_photo_analysis_prompt(self.plant, event))

    def test_pending_task_deadline_is_in_brasilia_time(self):
        deadline = datetime.now(BRT).replace(hour=21, minute=30, second=0, microsecond=0) + timedelta(days=2)
        self.session.add(BobRecommendation(user_id=self.owner.id, plant_id=self.plant.id, plant_name="Aurora",
                                           action="watering", recommended_at=at(DAY, 22), deadline=deadline.astimezone(timezone.utc)))
        self.session.commit()
        text = run(prompts.build_customer_context(self.db, self.owner.id))
        self.assertIn("recomendado em 10/12", text)
        self.assertIn(f"(prazo: {deadline:%d/%m} 21:30)", text)

    def test_grow_days_running(self):
        for hour, minute in NIGHT:
            with self.clock(at(DAY, hour, minute)):
                listed = run(grows.list_grows(current_user=self.owner, db=self.db))
            self.assertEqual(listed[0].days_running, 30)


if __name__ == "__main__":
    unittest.main()

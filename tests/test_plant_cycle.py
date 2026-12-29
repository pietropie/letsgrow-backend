"""Item 35: dia do ciclo, duração estimada e fase provável em /plants/summaries e /plants/{id}."""
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from app.api.v1 import plants
from app.models.event import GrowEvent
from app.models.strain import Strain
from app.services import brazil_time
from app.services.brazil_time import brazil_date, brazil_today
from test_home_suggestions import HomeBase

FIELDS = ("cycle_day", "cycle_total_days", "cycle_basis", "cycle_past_estimate", "phase_estimate")


class PlantCycleTests(HomeBase):
    def setUp(self):
        super().setUp()
        self.steps()
        self.plant.current_phase = "unknown"
        self.plant.strain_name = ""
        self.plant.strain_type = "unknown"
        self.plant.seed_type = "unknown"
        self.plant.flip_date = self.plant.harvest_date = self.plant.expected_harvest_days = None
        self.set(day=2)

    def set(self, day=None, flip_day=None, **fields):
        """day/flip_day: em que dia do ciclo a planta está e em que dia dele foi o flip."""
        if day is not None:
            self.plant.germination_date = self.today - timedelta(days=day - 1)
        if flip_day is not None:
            self.plant.flip_date = self.plant.germination_date + timedelta(days=flip_day - 1)
        for key, value in fields.items():
            setattr(self.plant, key, value)
        self.session.commit()

    def strain(self, name="Gelato", **fields):
        self.session.add(Strain(id=uuid.uuid4(), name=name, slug=name.lower(), source_file=f"strains/{name}.md", **fields))
        self.session.commit()

    def cycle(self):
        """Os campos do ciclo, conferindo que resumo e detalhe dizem o mesmo."""
        summary = self.api.get("/plants/summaries")
        detail = self.api.get(f"/plants/{self.plant.id}")
        self.assertEqual((summary.status_code, detail.status_code), (200, 200), summary.text + detail.text)
        summary, detail = summary.json()[str(self.plant.id)], detail.json()
        got = {k: summary[k] for k in FIELDS}
        self.assertEqual(got, {k: detail[k] for k in FIELDS})
        return got

    def check(self, day, total, basis, phase, past=False):
        self.assertEqual(self.cycle(), dict(zip(FIELDS, (day, total, basis, past, phase))))

    def test_new_auto_plant_shows_day_2_of_90(self):
        self.set(strain_type="auto")
        self.check(2, 90, "auto_default", "germination")
        self.session.expire_all()
        self.assertEqual((self.plant.current_phase, self.plant.expected_harvest_days), ("unknown", None))  # nada gravado

    def test_first_day_is_day_1_and_missing_or_future_date_is_null(self):
        self.set(day=1, strain_type="auto")
        self.assertEqual(self.cycle()["cycle_day"], 1)
        for value in (None, self.today + timedelta(days=1)):
            with self.subTest(value=value):
                self.set(germination_date=value)
                self.check(None, None, None, None)

    def test_auto_ignores_flowering_numbers(self):
        self.strain(strain_type="auto", flowering_days=63)
        self.set(strain_type="auto", strain_name="Gelato", expected_harvest_days=60, flip_day=1)
        self.check(2, 90, "auto_default", "germination")

    def test_autoflower_seed_counts_as_auto(self):
        self.set(seed_type="autoflower")
        self.check(2, 90, "auto_default", "germination")

    def test_photo_before_the_flip(self):
        self.set(day=50, strain_type="photo")
        self.check(50, 126, "photo_default", "veg")

    def test_photo_after_the_flip(self):
        self.strain(strain_type="photo", flowering_days=56, aliases=["Larry Bird"])
        self.set(day=50, flip_day=41, strain_type="photo", strain_name=" larry bird ", expected_harvest_days=70)
        self.check(50, 110, "flip_plus_expected", "flower")
        for empty in (None, 0):
            with self.subTest(expected=empty):
                self.set(expected_harvest_days=empty)
                self.check(50, 96, "flip_plus_strain", "flower")
        self.set(strain_name="Larry")  # nome parcial não vale
        self.check(50, 103, "flip_plus_default", "flower")

    def test_strain_without_usable_flowering_days_is_ignored(self):
        self.strain("Zero", strain_type="photo", flowering_days=0)
        self.strain("Nula", strain_type="photo")
        self.strain("Auto", strain_type="auto", flowering_days=75)
        self.set(day=50, flip_day=41, strain_type="photo")
        for name in ("Zero", "Nula", "Auto"):
            with self.subTest(name=name):
                self.set(strain_name=name)
                self.check(50, 103, "flip_plus_default", "flower")

    def test_flip_before_germination_has_no_estimate(self):
        self.set(day=10, flip_day=-3, strain_type="photo", expected_harvest_days=60)
        got = self.cycle()
        self.assertEqual((got["cycle_day"], got["cycle_total_days"], got["cycle_basis"]), (10, None, None))

    def test_unknown_type_uses_the_strain_only_when_it_is_auto(self):
        self.strain("Auto", strain_type="auto")
        self.strain("Foto", strain_type="photo", flowering_days=60)
        self.set(strain_name="Auto")
        self.check(2, 90, "strain_auto_default", "germination")
        for name in ("Foto", "Fora da Base", ""):
            with self.subTest(name=name):
                self.set(strain_name=name)
                self.check(2, None, None, "germination")
        self.set(strain_type="photo", strain_name="Auto")  # o que a pessoa informou vale mais que a ficha
        self.check(2, 126, "photo_default", "germination")

    def test_past_the_estimate_drops_the_total_and_flags_it(self):
        self.set(day=90, strain_type="auto")
        self.check(90, 90, "auto_default", "flower")
        self.set(day=91)
        self.check(91, None, "auto_default", None, past=True)

    def test_phase_ranges(self):
        cases = {
            "auto": {7: "germination", 8: "seedling", 21: "seedling", 22: "veg", 35: "veg", 36: "flower"},
            "photo": {7: "germination", 8: "seedling", 22: "veg", 36: "veg", 126: "veg", 127: "veg"},  # indoor sem flip: a estimativa acompanha
            "unknown": {7: "germination", 8: "seedling", 22: "veg", 35: "veg", 36: None},
        }
        for kind, days in cases.items():
            for day, phase in days.items():
                with self.subTest(kind=kind, day=day):
                    self.set(day=day, strain_type=kind)
                    self.assertEqual(self.cycle()["phase_estimate"], phase)

    def test_registered_phase_has_no_estimate(self):
        self.set(strain_type="auto", current_phase="veg")
        self.check(2, 90, "auto_default", None)

    def test_harvested_plant_stops_counting(self):
        self.set(day=100, strain_type="auto", current_phase="harvest", is_active=False,
                 harvest_date=self.today - timedelta(days=20))
        self.check(80, None, None, None)

    def test_archived_plant_stops_at_the_last_record(self):
        self.set(day=60, strain_type="auto", is_active=False)
        self.check(None, None, None, None)
        when = datetime.now(timezone.utc) - timedelta(days=30)
        self.session.add(GrowEvent(id=uuid.uuid4(), plant_id=self.plant.id, event_type="note", event_date=when))
        self.session.commit()
        self.session.expire_all()  # a sessão do teste é uma só; na API cada requisição tem a sua
        self.check((brazil_date(when) - self.plant.germination_date).days + 1, 90, "auto_default", None)

    def test_the_day_turns_at_midnight_in_brasilia(self):
        before = datetime(2026, 12, 30, 2, 59, tzinfo=timezone.utc)  # 23h59 do dia 29 em Brasília
        after = before + timedelta(minutes=1)                         # 0h00 do dia 30
        self.set(strain_type="auto", germination_date=brazil_date(before))
        for now, day in ((before, 1), (after, 2)):
            with self.subTest(now=now), patch.object(brazil_time, "datetime", wraps=datetime) as clock:
                clock.now.side_effect = lambda tz=None, now=now: now
                self.assertEqual(plants.brazil_today(), brazil_date(now))
                self.assertEqual(self.cycle()["cycle_day"], day)
        self.assertEqual(brazil_today(), brazil_date(datetime.now(timezone.utc)))


if __name__ == "__main__":
    unittest.main()

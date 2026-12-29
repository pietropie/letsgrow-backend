"""Item 35, parte 2, entrega C: tricomas e flip atrasado na estimativa do ciclo."""
import unittest
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select

from app.models.event import GrowEvent
from app.models.plant import Plant
from app.services.plant_cycle import CycleSignals, TrichomeReading, cycle_estimate
from test_bobby_changes import ChangesBase

START = date(2026, 9, 1)


def plant(**fields):
    return Plant(**{"strain_type": "auto", "current_phase": "flower", "germination_date": START, "is_active": True, **fields})


def reading(day, clear=0, amber=0):
    return TrichomeReading(f"r{day}", START + timedelta(days=day - 1), clear, amber)


def total(*readings, blocked=()):
    return cycle_estimate(plant(), None, frozenset(blocked), 1, CycleSignals(True, readings)).total


class TrichomeRules(unittest.TestCase):
    def test_clear_adds_7_only_near_the_end_and_with_a_majority(self):
        self.assertEqual([total(reading(82, 60)), total(reading(83, 60)), total(reading(83, 50))], [90, 97, 90])

    def test_clear_stops_at_14(self):
        self.assertEqual(total(reading(83, 60), reading(90, 60)), 104)
        self.assertEqual(total(reading(83, 60), reading(90, 60), reading(97, 60)), 104)

    def test_one_change_per_rule_every_7_days(self):
        self.assertEqual((total(reading(84, 60), reading(90, 60)), total(reading(84, 60), reading(91, 60))), (97, 104))

    def test_amber_moves_to_the_reading_day_down_to_14(self):
        self.assertEqual([total(reading(80, 0, 19)), total(reading(80, 0, 20)), total(reading(60, 0, 30)), total(reading(95, 0, 30))],
                         [90, 80, 76, 90])

    def test_mostly_clear_with_some_amber_does_not_rush(self):
        self.assertEqual(total(reading(85, 55, 25)), 97)

    def test_the_newest_reading_wins(self):
        self.assertEqual(total(reading(84, 60), reading(88, 0, 25)), 88)


class LateFlipRules(unittest.TestCase):
    def total(self, day, indoor=True, blocked=(), **fields):
        p = plant(**{"strain_type": "photo", "current_phase": "veg", **fields})
        return cycle_estimate(p, None, frozenset(blocked), day, CycleSignals(indoor))

    def test_never_less_than_today_plus_flowering(self):
        self.assertEqual([self.total(d).total for d in (63, 64, 70, 71)], [126, 133, 133, 140])
        self.assertEqual((self.total(63).basis, self.total(64).basis), ("photo_default", "flip_late"))
        for day in range(1, 300):
            self.assertGreaterEqual(self.total(day).total, day + 63)

    def test_uses_the_plant_flowering_days(self):
        self.assertEqual(self.total(64, expected_harvest_days=70).total, 140)

    def test_only_indoor_photos_that_have_not_flowered(self):
        self.assertEqual(self.total(100, indoor=False).total, 126)
        self.assertEqual(self.total(100, current_phase="flower").total, 126)
        self.assertEqual(self.total(100, strain_type="auto").total, 90)
        self.assertEqual(self.total(100, flip_date=START + timedelta(days=80)).basis, "flip_plus_default")

    def test_undone_stops_at_the_previous_step(self):
        key = self.total(71).causes[0].key
        self.assertEqual([self.total(d, blocked=[key]).total for d in (71, 200)], [133, 133])


class SignalHistoryTests(ChangesBase):
    def setUp(self):
        super().setUp()
        self.set(display_name="Aurora", current_phase="flower", germination_date=self.day(85))
        self.refresh()

    def read(self, status=201, days_ago=0, **pct):
        when = datetime.now(timezone.utc) - timedelta(days=days_ago)
        response = self.api.post(f"/plants/{self.plant.id}/events", json={
            "event_type": "trichome_reading", "event_date": when.isoformat(), **pct})
        self.assertEqual(response.status_code, status, response.text)
        return response.json()["id"]

    def test_reading_changes_the_estimate_and_undo_ignores_only_that_reading(self):
        event = self.read(trichome_clear_pct=70)
        change = self.summary()["last_bobby_change"]
        self.assertEqual((change["rule"], change["old_value"], change["new_value"], change["can_undo"]),
                         ("trichomes_clear", 90, 97, True))
        self.assertIn("70% transparentes", change["reason"])
        self.undo(change["id"])
        self.refresh()
        self.assertEqual((self.summary()["cycle_total_days"], len(self.changes())), (90, 1))
        saved = self.session.execute(select(GrowEvent)).scalar_one()
        self.assertEqual((str(saved.id), saved.trichome_clear_pct), (event, 70))  # o registro fica
        self.read(trichome_amber_pct=30)
        self.assertEqual(self.summary()["cycle_total_days"], 85)

    def test_editing_or_deleting_the_reading_recalculates(self):
        event = self.read(trichome_clear_pct=70)
        url = f"/plants/{self.plant.id}/events/{event}"
        self.assertEqual(self.api.patch(url, json={"trichome_clear_pct": 40}).status_code, 200)
        change = self.summary()["last_bobby_change"]
        self.assertEqual((change["old_value"], change["new_value"], change["reason"], change["can_undo"]),
                         (97, 90, "Os registros de tricomas mudaram.", False))

    def test_strain_and_reading_together(self):
        self.set(germination_date=self.day(78))
        self.strain(days=80)
        self.patch_plant(strain_name="Dream Auto")
        self.read(trichome_clear_pct=70)
        change = self.summary()["last_bobby_change"]
        self.assertEqual((change["old_value"], change["new_value"]), (80, 87))
        self.assertEqual(self.summary()["cycle_basis"], "strain_cycle")
        self.undo(change["id"])
        self.refresh()
        self.assertEqual((self.summary()["cycle_total_days"], len(self.changes())), (80, 2))

    def test_future_readings_wait(self):
        self.read(days_ago=-2, trichome_clear_pct=70)
        self.assertEqual(self.summary()["cycle_total_days"], 90)

    def test_late_flip_is_logged_undone_and_ended_by_the_flip(self):
        self.set(strain_type="photo", current_phase="veg", germination_date=self.day(71))
        self.refresh()
        change = self.summary()["last_bobby_change"]
        self.assertEqual((change["rule"], change["old_value"], change["new_value"]), ("flip_late", 133, 140))
        self.undo(change["id"])
        self.refresh()
        self.assertEqual(self.summary()["cycle_total_days"], 133)
        response = self.api.post(f"/plants/{self.plant.id}/events", json={
            "event_type": "flip", "event_date": datetime.now(timezone.utc).isoformat()})
        self.assertEqual(response.status_code, 201)
        body = self.summary()
        self.assertEqual((body["cycle_total_days"], body["cycle_basis"]), (70 + 63, "flip_plus_default"))


if __name__ == "__main__":
    unittest.main()

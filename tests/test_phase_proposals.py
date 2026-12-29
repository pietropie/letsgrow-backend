"""Item 35, parte 2, entrega B: o Bobby pergunta a mudança de fase; só a pessoa muda."""
import asyncio
import unittest
import uuid
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.api.v1 import grows
from app.models.bob import BobRecommendation
from app.models.event import GrowEvent
from app.models.plant import Plant
from app.models.sensor import HubRelay
from app.rag.prompts import build_customer_context
from app.services import phase_proposals
from app.services.bob_accountability import fulfill_matching_recommendations, upsert_actionable_recommendations
from app.services.bob_rules import BobStep, compute_bob_steps
from test_bobby_changes import ChangesBase
from test_home_suggestions import run

TODAY = date(2026, 12, 29)


def expected(day=None, today=TODAY, total=None, grow=None, **fields):
    plant = Plant(**{"is_active": True, "current_phase": "unknown", "strain_type": "auto",
                     "germination_date": today - timedelta(days=day - 1) if day else None, **fields})
    grow = SimpleNamespace(**{"grow_type": "indoor", "photoperiod_light_minutes": None, **(grow or {})})
    target = phase_proposals.expected_phase(plant, grow, None, total, today)
    return target.action if target else None


class RuleTests(unittest.TestCase):
    def test_age_thresholds_on_the_day_and_the_day_before(self):
        self.assertEqual([expected(d) for d in (1, 7, 8, 21, 22, 35, 36)],
                         ["germination:age"] * 2 + ["seedling:age"] * 2 + ["veg:age"] * 2 + ["flower:age"])
        self.assertIsNone(expected())
        for kind in ("photo", "unknown"):
            self.assertEqual(expected(60, strain_type=kind), "veg:age")

    def test_only_forward_and_never_harvest(self):
        self.assertIsNone(expected(21, current_phase="seedling"))
        self.assertEqual(expected(22, current_phase="seedling"), "veg:age")
        self.assertIsNone(expected(10, current_phase="veg"))
        for phase in ("flower", "late_flower", "harvest", "drying", "curing", "done"):
            self.assertIsNone(expected(200, current_phase=phase))
        self.assertIsNone(expected(36, is_active=False))
        self.assertIsNone(expected(36, harvest_date=TODAY))

    def test_past_the_estimate_age_says_nothing(self):
        self.assertEqual(expected(90, total=90), "flower:age")
        self.assertIsNone(expected(91, total=90))

    def test_indoor_light(self):
        light = lambda m, day=30, **f: expected(day, grow={"photoperiod_light_minutes": m}, **{"strain_type": "photo", **f})
        self.assertEqual((light(720), light(721)), ("flower:light", "veg:age"))
        self.assertEqual(light(720, strain_type="unknown"), "flower:light")
        self.assertEqual(light(720, day=21), "seedling:age")  # muda em 12/12 ainda é muda
        self.assertEqual(light(720, day=None, current_phase="veg"), "flower:light")
        self.assertEqual(light(720, strain_type="auto"), "veg:age")  # a automática não depende da luz

    def test_outdoor_season(self):
        for kind in ("outdoor", "greenhouse"):
            at = lambda today, day=60, **f: expected(day, today=today, grow={"grow_type": kind}, **{"strain_type": "photo", **f})
            self.assertEqual([at(date(2027, m, d)) for m, d in ((1, 31), (2, 1), (8, 31), (9, 1))],
                             ["veg:age", "flower:season", "flower:season", "veg:age"])
            self.assertEqual((at(date(2027, 3, 1), 41), at(date(2027, 3, 1), 42)), ("veg:age", "flower:season"))
            self.assertEqual(at(date(2027, 3, 1), strain_type="unknown"), "veg:age")

    def test_registered_flip(self):
        self.assertEqual(expected(60, strain_type="photo", flip_date=TODAY), "flower:flip")
        self.assertEqual(expected(60, strain_type="photo", flip_date=TODAY + timedelta(days=1)), "veg:age")

    def test_flip_tip_is_silent_while_the_question_is_open(self):
        plant = Plant(id=uuid.uuid4(), current_phase="veg", strain_type="photo", strain_name="X", is_active=True,
                      germination_date=TODAY - timedelta(days=60))
        tips = lambda **kw: [s.action for s in asyncio.run(compute_bob_steps(plant, [], TODAY, **kw))]
        self.assertIn("flip", tips())
        self.assertNotIn("flip", tips(flower_proposed=True))


class ProposalBase(ChangesBase):
    def setUp(self):
        super().setUp()
        HubRelay.__table__.create(self.engine, checkfirst=True)
        self.app.include_router(grows.router, prefix="/grows")
        self.set(display_name="Aurora", germination_date=self.day(36), current_phase="veg")

    def rows(self):
        self.session.expire_all()
        return self.session.execute(select(BobRecommendation).where(BobRecommendation.kind == "phase")
                                    .order_by(BobRecommendation.created_at)).scalars().all()

    def events(self):
        return self.session.execute(select(GrowEvent).where(GrowEvent.plant_id == self.plant.id)).scalars().all()

    def proposal(self, refresh=True):
        if refresh:
            self.refresh()
        summary = self.get(f"/plants/{self.plant.id}/summary")["phase_proposal"]
        self.assertEqual(self.get(f"/plants/{self.plant.id}")["phase_proposal"], summary)
        return summary

    def answer(self, action, proposal_id, status=200, **kwargs):
        response = self.api.post(f"/plants/{self.plant.id}/phase-proposal/{proposal_id}/{action}", **kwargs)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def wake(self):
        rec = [r for r in self.rows() if not r.followed_up][0]
        rec.snoozed_until = datetime.now(timezone.utc) - timedelta(minutes=1)
        self.session.commit()


class ProposalTests(ProposalBase):
    def test_a_proposal_never_changes_the_plant(self):
        self.assertIsNone(self.proposal(refresh=False))  # abrir a tela não cria nada
        body = self.proposal()
        self.assertEqual({k: body[k] for k in body if k != "id"}, {
            "from_phase": "veg", "to_phase": "flower", "title": "Parece que entrou em floração. Confirmar?",
            "reason": "Dia 36 de uma automática.", "suggested_date": self.today.isoformat(),
            "min_date": self.day(36).isoformat(), "style": "statement"})
        self.refresh()
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual((self.plant.current_phase, self.plant.flip_date, self.events()), ("veg", None, []))

    def test_confirm_uses_the_diary_and_repeating_it_adds_nothing(self):
        proposal = self.proposal()["id"]
        when = (self.today - timedelta(days=2)).isoformat()
        for _ in range(2):
            body = self.answer("confirm", proposal, json={"date": when})
            self.assertEqual((body["current_phase"], body["flip_date"], body["phase_proposal"]), ("flower", when, None))
            self.assertEqual(len(body["events"]), 1)
        event = self.events()[0]
        self.assertEqual((event.event_type, event.event_metadata["origin"]), ("flip", "bobby_proposal"))
        self.assertEqual(self.ranges()["phase_basis"], "plants")
        self.answer("confirm", proposal, 409, json={"date": self.today.isoformat()})
        self.answer("dismiss", proposal, 409)

    def test_confirm_without_a_body_uses_the_suggested_date(self):
        self.assertEqual(self.answer("confirm", self.proposal()["id"])["flip_date"], self.today.isoformat())

    def test_germination_suggests_the_germination_date(self):
        self.set(current_phase="unknown", germination_date=self.day(4))
        body = self.proposal()
        self.assertEqual((body["to_phase"], body["suggested_date"]), ("germination", self.day(4).isoformat()))
        self.assertEqual(self.answer("confirm", body["id"])["germination_date"], self.day(4).isoformat())

    def test_dates_outside_the_range_are_refused(self):
        proposal = self.proposal()["id"]
        for when in (self.today + timedelta(days=1), self.day(37)):
            self.answer("confirm", proposal, 422, json={"date": when.isoformat()})
        self.assertEqual(self.events(), [])
        self.answer("confirm", proposal, json={"date": self.day(36).isoformat()})

    def test_not_yet_waits_7_then_14_days_and_stops_at_the_third(self):
        proposal = self.proposal()["id"]
        for days in (7, 14):
            until = datetime.fromisoformat(self.answer("dismiss", proposal)["snoozed_until"].replace("Z", "+00:00"))
            self.assertAlmostEqual((until - datetime.now(timezone.utc)).total_seconds(), days * 86400, delta=60)
            count = self.rows()[0].dismiss_count
            self.answer("dismiss", proposal)  # toque duplo não conta de novo
            self.assertEqual(self.rows()[0].dismiss_count, count)
            self.assertIsNone(self.proposal())
            self.answer("confirm", proposal, 409)
            self.wake()
            self.assertEqual(self.proposal()["id"], proposal)
        self.assertIsNone(self.answer("dismiss", proposal)["snoozed_until"])
        self.assertIsNone(self.proposal())
        self.assertEqual((len(self.rows()), self.rows()[0].outcome, self.events()), (1, "declined", []))

    def test_outdoor_is_a_question_and_waits_14_days(self):
        self.set(strain_type="photo")
        self.set(self.grow, grow_type="outdoor")
        with patch.object(phase_proposals, "OUTDOOR_MONTHS", range(1, 13)), patch.object(phase_proposals, "OUTDOOR_FROM_DAY", 30):
            body = self.proposal()
            self.assertEqual((body["style"], body["title"], body["reason"]), (
                "question", "Já apareceram pelinhos brancos nos nós da Aurora?", "Se sim, ela entrou em floração."))
            until = datetime.fromisoformat(self.answer("dismiss", body["id"])["snoozed_until"].replace("Z", "+00:00"))
        self.assertGreater(until, datetime.now(timezone.utc) + timedelta(days=13))

    def test_not_yet_also_holds_the_estimated_phase_and_the_targets(self):
        self.set(current_phase="unknown", germination_date=self.day(22))
        body = self.proposal()
        self.assertEqual((body["to_phase"], self.ranges()["phase"]), ("veg", "veg"))
        self.answer("dismiss", body["id"])
        self.assertEqual(self.summary()["phase_estimate"], "seedling")
        self.assertEqual(self.ranges()["phase"], "seedling")
        self.set(germination_date=self.day(36))  # outra fase, outra pergunta
        self.assertEqual(self.proposal()["to_phase"], "flower")
        self.assertEqual(self.summary()["phase_estimate"], "flower")
        self.assertEqual([r.outcome for r in self.rows()], ["superseded", None])

    def test_the_person_registering_the_phase_closes_the_proposal(self):
        proposal = self.proposal()["id"]
        response = self.api.post(f"/plants/{self.plant.id}/events", json={
            "event_type": "flip", "event_date": datetime.now(timezone.utc).isoformat()})
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual((self.proposal(refresh=False), self.rows()[0].outcome), (None, "closed"))
        self.answer("confirm", proposal, 409)
        self.assertEqual(len(self.events()), 1)

    def test_going_back_after_confirming_counts_as_not_yet(self):
        self.answer("confirm", self.proposal()["id"])
        self.patch_plant(current_phase="veg")
        self.assertIsNone(self.proposal())
        self.assertEqual((self.rows()[0].dismiss_count, self.rows()[0].outcome), (1, None))

    def test_changing_the_light_asks_right_away_and_silences_the_tip(self):
        self.set(strain_type="photo", germination_date=self.day(60))
        self.assertIsNone(self.proposal())
        self.assertFalse(run(phase_proposals.flower_proposed(self.db, self.plant)))
        response = self.api.patch(f"/grows/{self.grow.id}", json={"photoperiod_hours": "12/12"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.proposal(refresh=False)["reason"], "A luz do ambiente está em 12 horas por dia ou menos.")
        self.assertTrue(run(phase_proposals.flower_proposed(self.db, self.plant)))

    def test_archived_plants_have_no_proposal(self):
        proposal = self.proposal()["id"]
        self.assertEqual(self.api.delete(f"/plants/{self.plant.id}").status_code, 200)
        self.assertIsNone(self.proposal(refresh=False))
        self.answer("confirm", proposal, 409)

    def test_other_accounts_get_404(self):
        proposal = self.proposal()["id"]
        self.current = self.other
        self.answer("confirm", proposal, 404)
        self.answer("dismiss", proposal, 404)
        self.assertEqual(self.events(), [])

    def test_only_one_open_proposal_per_plant_in_the_database(self):
        self.proposal()
        now = datetime.now(timezone.utc)
        self.session.add(BobRecommendation(user_id=self.owner.id, plant_id=self.plant.id, plant_name="A", kind="phase",
                                           action="veg:age", deadline=now, payload={"to_phase": "veg", "rule": "age"}))
        with self.assertRaises(IntegrityError):
            self.session.commit()
        self.session.rollback()

    def test_tasks_and_proposals_do_not_mix(self):
        proposal = self.proposal()["id"]
        rec = self.rows()[0]
        rec.deadline = datetime.now(timezone.utc) + timedelta(days=5)  # mesmo sem a proteção do prazo
        self.session.commit()
        self.assertNotIn("flower:age", run(build_customer_context(self.db, self.owner.id)))
        response = self.client.post(f"/plants/bob-recommendations/{proposal}/fulfill", json={"fulfilled": True})
        self.assertEqual(response.status_code, 404)
        step = BobStep(tier="attention", action="flower:age", message="x", plant_id=self.plant.id, reason="x")
        task = run(upsert_actionable_recommendations(self.db, self.owner.id, self.plant, [step]))
        self.assertEqual(task.kind, "task")
        event = GrowEvent(plant_id=self.plant.id, event_type="flip", event_date=datetime.now(timezone.utc))
        run(fulfill_matching_recommendations(self.db, self.owner.id, self.plant.id, event))
        self.assertFalse(self.rows()[0].followed_up)
        alerts = self.client.get("/plants/bob-alerts")
        self.assertEqual(alerts.status_code, 200, alerts.text)
        self.assertNotIn("flower:age", alerts.text)


if __name__ == "__main__":
    unittest.main()

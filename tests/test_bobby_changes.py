"""Item 35, parte 2, entrega A: ciclo por strain, metas pela fase estimada, histórico e Desfazer."""
import unittest
import uuid
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.api.v1 import admin_strains, bobby_changes as routes, diary, grows, ideal_ranges, plants
from app.database import get_db
from app.models.base import Base
from app.models.bob import BobAnomaly, BobChange, BobRecommendation
from app.models.environment_reading import EnvironmentReading
from app.models.event import GrowEvent
from app.models.grow import Grow, GrowIdealRange
from app.models.plant import Plant
from app.models.pot import Pot
from app.models.sensor import SensorDevice, SensorReading
from app.models.strain import Strain
from app.models.user import User
from app.services import bobby_changes
from app.api.v1.admin import require_admin_token
from app.services.auth import get_current_user
from app.services.brazil_time import brazil_today
from app.services.strain_catalog import build_strain_kwargs, upsert_strains
from test_home_suggestions import HomeBase, run

WIKI = Path(__file__).resolve().parents[2] / "Brain" / "wiki" / "strains"


class ChangesBase(HomeBase):
    def setUp(self):
        super().setUp()
        GrowIdealRange.__table__.create(self.engine, checkfirst=True)
        self.app.include_router(routes.router)
        self.app.include_router(ideal_ranges.router, prefix="/grows")
        self.api = TestClient(self.app)
        self.addCleanup(self.api.close)
        self.steps()
        self.enterContext(patch("app.api.v1.plants.check_plant_limit"))
        self.set(display_name="Planta", current_phase="unknown", strain_name="", strain_type="auto", seed_type="unknown",
                 germination_date=self.day(2))

    def day(self, n):
        """Data de germinação de uma planta que hoje está no dia n."""
        return self.today - timedelta(days=n - 1)

    def set(self, plant=None, **fields):
        for key, value in fields.items():
            setattr(plant or self.plant, key, value)
        self.session.commit()

    def add_plant(self, name, **fields):
        plant = Plant(id=uuid.uuid4(), user_id=self.owner.id, grow_id=self.grow.id, display_name=name, strain_name="", **fields)
        self.session.add(plant)
        self.session.commit()
        return plant

    def strain(self, name="Dream Auto", days=75, **fields):
        row = Strain(id=uuid.uuid4(), name=name, slug=name.lower().replace(" ", "-"), source_file="x.md",
                     **{"strain_type": "auto", "cycle_total_days": days, **fields})
        self.session.add(row)
        self.session.commit()
        return row

    def get(self, path, status=200):
        response = self.api.get(path)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def patch_plant(self, **body):
        response = self.api.patch(f"/plants/{self.plant.id}", json=body)
        self.assertEqual(response.status_code, 200, response.text)

    def summary(self):
        body = self.get(f"/plants/{self.plant.id}/summary")
        detail = self.get(f"/plants/{self.plant.id}")
        keys = ("cycle_total_days", "cycle_basis", "harvest_estimate_date", "last_bobby_change")
        self.assertEqual({k: body[k] for k in keys}, {k: detail[k] for k in keys})
        return body

    def changes(self):
        return self.get(f"/plants/{self.plant.id}/bobby-changes")

    def ranges(self):
        return self.get(f"/grows/{self.grow.id}/ideal-ranges")

    def refresh(self):
        run(bobby_changes.refresh_all(self.db))

    def sheet(self, name):
        """A variedade já estava na planta e a ficha dela ganhou o número: quem muda é o Bobby."""
        self.set(strain_name=name)
        self.refresh()

    def undo(self, change_id, status=200):
        response = self.api.post(f"/bobby-changes/{change_id}/undo")
        self.assertEqual(response.status_code, status, response.text)
        return response.json()


class CycleTests(ChangesBase):
    def test_strain_cycle_replaces_90_with_history_and_harvest_date(self):
        self.strain()
        self.sheet("Dream Auto")
        body = self.summary()
        self.assertEqual((body["cycle_total_days"], body["cycle_basis"]), (75, "strain_cycle"))
        self.assertEqual(body["harvest_estimate_date"], (self.day(2) + timedelta(days=74)).isoformat())
        change = body["last_bobby_change"]
        self.assertEqual((change["old_label"], change["new_label"], change["can_undo"]), ("90 dias", "75 dias", True))
        self.assertEqual(change["reason"], "A ficha da Dream Auto indica 75 dias do plantio à colheita.")
        self.assertEqual(self.changes(), [change])

    def test_undo_returns_to_90_and_does_not_come_back_with_the_same_data(self):
        strain = self.strain()
        self.sheet("Dream Auto")
        done = self.undo(self.changes()[0]["id"])
        self.assertIsNotNone(done["undone_at"])
        self.assertFalse(done["can_undo"])
        for _ in range(2):
            self.refresh()
            body = self.summary()
            self.assertEqual((body["cycle_total_days"], body["cycle_basis"]), (90, "auto_default"))
            self.assertEqual(len(self.changes()), 1)
        self.undo(done["id"], 409)
        strain.cycle_total_days = 70  # a ficha mudou: é um dado novo
        self.session.commit()
        self.refresh()
        self.assertEqual(self.summary()["cycle_total_days"], 70)
        self.assertEqual(len(self.changes()), 2)

    def test_first_estimate_is_silent_and_later_ones_are_logged_without_undo(self):
        self.refresh()
        self.assertEqual(self.changes(), [])
        self.assertIsNone(self.summary()["last_bobby_change"])
        self.patch_plant(strain_type="photo")
        self.assertIsNone(self.summary()["last_bobby_change"])
        change = self.changes()[0]
        self.assertEqual((change["old_label"], change["new_label"], change["can_undo"]), ("90 dias", "126 dias", False))
        self.undo(change["id"], 409)

    def test_only_the_change_in_effect_can_be_undone(self):
        self.strain()
        self.sheet("Dream Auto")
        first = self.changes()[0]["id"]
        self.patch_plant(strain_type="photo")
        self.assertEqual([c["can_undo"] for c in self.changes()], [False, False])
        self.undo(first, 409)

    def test_strain_cycle_only_for_autoflowers(self):
        self.strain()
        self.strain("Foto", days=75, strain_type="photo")
        self.set(strain_type="photo", strain_name="Dream Auto")
        self.assertEqual(self.summary()["cycle_basis"], "photo_default")
        self.set(strain_type="auto", strain_name="Foto")
        self.assertEqual(self.summary()["cycle_basis"], "auto_default")

    def test_a_90_day_strain_changes_nothing_for_the_person(self):
        self.strain("Domina", days=90)
        self.patch_plant(strain_name="Domina")
        self.assertEqual(self.summary()["cycle_basis"], "strain_cycle")
        self.assertEqual(self.changes(), [])

    def test_records_are_never_touched(self):
        self.strain()
        self.set(expected_harvest_days=60)
        before = {c.key: getattr(self.plant, c.key) for c in Plant.__table__.columns if c.key not in ("updated_at", "strain_name")}
        self.sheet("Dream Auto")
        self.undo(self.changes()[0]["id"])
        self.session.expire_all()
        self.assertEqual(before, {k: getattr(self.plant, k) for k in before})

    def test_other_accounts_get_404(self):
        self.strain()
        self.sheet("Dream Auto")
        change = self.changes()[0]["id"]
        self.current = self.other
        self.get(f"/plants/{self.plant.id}/bobby-changes", 404)
        self.get(f"/grows/{self.grow.id}/bobby-changes", 404)
        self.undo(change, 404)

    def test_a_failure_to_log_never_breaks_the_request(self):
        with patch.object(bobby_changes, "_refresh_plant", side_effect=RuntimeError("x")), self.assertLogs(bobby_changes.logger):
            self.patch_plant(pot_label="Vaso 1")
        self.assertEqual(self.summary()["cycle_total_days"], 90)


class InformedTests(ChangesBase):
    """"Você informou…" só quando foi mesmo o dado editado que mudou a estimativa."""

    def setUp(self):
        super().setUp()
        self.set(strain_type="photo", germination_date=self.day(41), current_phase="veg")
        self.refresh()

    def newest(self, origin, old, new):
        change = self.changes()[0]
        self.assertEqual((change["origin"], change["old_value"], change["new_value"]), (origin, old, new), change)
        self.assertEqual(self.summary()["cycle_total_days"], new)
        announced = self.summary()["last_bobby_change"]
        if origin == "person":
            self.assertFalse(change["can_undo"])
            self.assertIsNone(announced)
            self.undo(change["id"], 409)
        else:
            self.assertEqual(announced, change)
        return change["reason"]

    def test_flip_date(self):
        flip = self.today - timedelta(days=5)
        self.patch_plant(flip_date=flip.isoformat())
        self.assertEqual(self.newest("person", 126, 98),
                         f"Você informou o flip em {flip:%d/%m/%Y}: são mais 63 dias de floração, o padrão.")
        self.patch_plant(expected_harvest_days=70)
        self.assertEqual(self.newest("person", 98, 105), f"Você informou os dias de floração: 70. Flip em {flip:%d/%m/%Y} "
                                                         "mais 70 dias de floração informados na planta.")
        self.patch_plant(flip_date=None)
        self.assertEqual(self.newest("person", 105, 126),
                         "Você retirou a data do flip. Sem flip registrado, vale a estimativa padrão de 126 dias.")

    def test_flip_event_and_diary_for_many_plants(self):
        flip = self.today - timedelta(days=5)
        body = {"event_type": "flip", "event_date": f"{flip}T15:00:00Z"}
        response = self.api.post(f"/plants/{self.plant.id}/events", json=body)
        self.assertEqual(response.status_code, 201, response.text)
        self.assertTrue(self.newest("person", 126, 98).startswith(f"Você informou o flip em {flip:%d/%m/%Y}: são mais 63"))

        self.app.include_router(diary.router, prefix="/diary")
        bia = self.add_plant("Bia", strain_type="photo", current_phase="veg", germination_date=self.day(41))
        self.refresh()
        response = self.api.post("/diary", json={**body, "plant_ids": [str(bia.id), str(self.plant.id)]})
        self.assertEqual(response.status_code, 201, response.text)
        change = self.get(f"/plants/{bia.id}/bobby-changes")[0]
        self.assertEqual((change["origin"], change["new_value"]), ("person", 98))
        self.assertEqual(len(self.changes()), 1)

    def test_outdoor_uses_the_name_on_the_screen(self):
        self.grow.grow_type = "outdoor"
        self.set(flip_date=None)
        flip = self.today - timedelta(days=5)
        self.patch_plant(flip_date=flip.isoformat())
        self.assertTrue(self.newest("person", 126, 98).startswith(f"Você informou o início da floração em {flip:%d/%m/%Y}:"))

    def test_confirming_the_proposal_is_the_person_informing(self):
        self.grow.photoperiod_light_minutes = 720
        self.session.commit()
        self.refresh()
        proposal = self.get(f"/plants/{self.plant.id}")["phase_proposal"]
        response = self.api.post(f"/plants/{self.plant.id}/phase-proposal/{proposal['id']}/confirm")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(self.newest("person", 126, 103).startswith(f"Você informou o flip em {self.today:%d/%m/%Y}"))

    def test_type_and_strain(self):
        self.patch_plant(strain_type="auto")
        self.assertEqual(self.newest("person", 126, 90), "Você informou o tipo: automática. Automática sem ciclo próprio "
                                                         "na ficha: estimativa padrão de 90 dias.")
        self.patch_plant(strain_type="photo")
        self.assertEqual(self.newest("person", 90, 126),
                         "Você informou o tipo: fotoperiódica. Sem flip registrado, vale a estimativa padrão de 126 dias.")
        self.strain()
        self.patch_plant(strain_type="auto", strain_name="Dream Auto")
        self.assertEqual(self.newest("person", 126, 75), "Você informou o tipo (automática) e a variedade (Dream Auto). "
                                                         "A ficha da Dream Auto indica 75 dias do plantio à colheita.")

    def test_a_field_that_does_not_matter_is_not_blamed(self):
        self.strain()
        self.set(strain_type="auto", strain_name="Dream Auto")
        self.refresh()
        self.assertEqual(self.newest("bobby", 90, 75), "A ficha da Dream Auto indica 75 dias do plantio à colheita.")
        self.patch_plant(pot_label="Vaso 2", strain_type="photo")
        self.assertTrue(self.newest("person", 75, 126).startswith("Você informou o tipo: fotoperiódica. "))

    def test_a_sheet_change_seen_during_an_unrelated_edit_stays_with_the_bobby(self):
        row = self.strain()
        self.set(strain_type="auto", strain_name="Dream Auto")
        self.refresh()
        row.cycle_total_days = 80
        self.session.commit()
        self.patch_plant(pot_label="Vaso 2", expected_harvest_days=50)
        self.assertEqual(self.newest("bobby", 90, 80), "A ficha da Dream Auto indica 80 dias do plantio à colheita.")
        row.cycle_total_days = None  # o número saiu da ficha
        self.session.commit()
        self.refresh()
        self.assertEqual(self.newest("bobby", 80, 90), "Automática sem ciclo próprio na ficha: estimativa padrão de 90 dias.")

    def test_grow_type_and_daily_routine(self):
        self.app.include_router(grows.router, prefix="/grows")
        self.set(germination_date=self.day(71))
        self.refresh()
        self.assertIn("Sem flip registrado, a floração ainda não começou", self.newest("bobby", 133, 140))
        response = self.api.patch(f"/grows/{self.grow.id}", json={"grow_type": "outdoor"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.newest("person", 140, 126), "Você informou o tipo do ambiente: externo. "
                                                          "Sem flip registrado, vale a estimativa padrão de 126 dias.")

    def test_moving_to_another_grow(self):
        self.set(germination_date=self.day(71))
        self.refresh()
        outside = Grow(id=uuid.uuid4(), user_id=self.owner.id, name="Quintal", grow_type="outdoor", start_date=self.today)
        self.session.add(outside)
        self.session.commit()
        self.patch_plant(grow_id=str(outside.id))
        self.assertTrue(self.newest("person", 140, 126).startswith("Você informou o tipo do ambiente: externo."))

    def test_first_edit_before_any_history_shows_the_previous_estimate(self):
        self.session.query(BobChange).delete()
        self.session.commit()
        self.patch_plant(strain_type="auto")
        self.newest("person", 126, 90)

    def test_long_names_fit_the_column(self):
        name = "Dream Auto " + "x" * 89
        self.strain(name, days=75)
        self.patch_plant(strain_type="auto", strain_name=name, germination_date=self.day(40).isoformat())
        self.assertLessEqual(len(self.newest("person", 126, 75)), 300)
        self.assertEqual(len(bobby_changes._fit("a" * 400)), BobChange.__table__.c.reason.type.length)


class TargetTests(ChangesBase):
    def humidity(self, body):
        band = next(r for r in body["ranges"] if r["metric"] == "humidity_air")
        return band["min"], band["max"]

    def test_new_seedling_gets_seedling_targets(self):
        body = self.ranges()
        self.assertEqual((body["phase"], body["phase_basis"], self.humidity(body)), ("germination", "estimated", (75, 85)))
        self.assertEqual(body["phase_mix"], [{"phase": "germination", "count": 1, "estimated": 1,
                                              "plants": [{"id": str(self.plant.id), "name": "Planta"}]}])

    def test_age_alone_never_gives_flower_targets(self):
        self.set(germination_date=self.day(50))
        self.assertEqual(self.summary()["phase_estimate"], "flower")
        body = self.ranges()
        self.assertEqual((body["phase"], body["phase_basis"]), ("veg", "estimated"))
        self.set(strain_type="photo", flip_date=self.day(5))  # o flip é um dado registrado
        self.assertEqual(self.ranges()["phase"], "flower")

    def test_no_phase_and_no_date_keeps_the_assumed_veg(self):
        self.set(germination_date=None)
        body = self.ranges()
        self.assertEqual((body["phase"], body["phase_basis"], body["phase_mix"]), ("unknown", "assumed", []))

    def test_majority_wins_and_the_mix_names_who_is_out(self):
        self.add_plant("Bia", current_phase="flower")
        body = self.ranges()
        self.assertEqual((body["phase"], body["phase_basis"]), ("flower", "plants"))  # empate: a mais avançada
        self.add_plant("Caju", current_phase="unknown", strain_type="auto", germination_date=self.day(3))
        body = self.ranges()
        self.assertEqual((body["phase"], body["phase_basis"]), ("germination", "estimated"))
        self.assertEqual([(m["phase"], m["count"], m["estimated"]) for m in body["phase_mix"]],
                         [("flower", 1, 0), ("germination", 2, 2)])
        self.assertEqual(body["phase_mix"][0]["plants"][0]["name"], "Bia")

    def test_change_is_logged_and_undo_holds_until_the_phase_changes_again(self):
        self.refresh()
        self.assertIsNone(self.ranges()["last_bobby_change"])
        self.set(germination_date=self.day(22))
        self.refresh()
        change = self.ranges()["last_bobby_change"]
        self.assertEqual((change["old_label"], change["new_label"]), ("Metas de muda", "Metas de vegetativo"))
        self.assertEqual(change["reason"], "Planta está em vegetativo, pela idade.")
        self.undo(change["id"])
        for _ in range(2):
            self.refresh()
            self.assertEqual(self.humidity(self.ranges()), (75, 85))
        self.assertEqual(len(self.get(f"/grows/{self.grow.id}/bobby-changes")), 1)
        self.patch_plant(current_phase="flower")
        body = self.ranges()
        self.assertEqual((body["phase"], self.humidity(body)), ("flower", (45, 60)))
        self.assertEqual(body["last_bobby_change"]["old_label"], "Metas de muda")

    def test_custom_range_always_wins_and_is_not_changed(self):
        self.session.add(GrowIdealRange(grow_id=self.grow.id, metric="humidity_air", min_value=50, max_value=58))
        self.session.commit()
        self.patch_plant(current_phase="flower")
        self.assertEqual(self.humidity(self.ranges()), (50, 58))

    def test_moving_a_plant_refreshes_both_grows(self):
        self.refresh()
        self.add_plant("Bia", current_phase="flower")
        self.refresh()
        count = len(self.get(f"/grows/{self.grow.id}/bobby-changes"))
        with patch.object(bobby_changes, "_refresh_grow", wraps=bobby_changes._refresh_grow) as spy:
            run(bobby_changes.refresh(self.db, [self.plant.id], [self.other_grow.id]))
        self.assertEqual({c.args[1] for c in spy.call_args_list}, {self.grow.id, self.other_grow.id})
        self.assertEqual(len(self.get(f"/grows/{self.grow.id}/bobby-changes")), count)


class CatalogTests(ChangesBase):
    def test_wiki_cycle_uses_the_highest_number_and_keeps_admin_values(self):
        doc = "---\ntitle: X Auto\ntype: strain\ntags: [automática]\nfloração_dias: 55\n{}---\n"
        kwargs = build_strain_kwargs("x", doc.format("ciclo_total_dias: 50–60\n"), "x.md")
        self.assertEqual((kwargs["cycle_total_days"], kwargs["flowering_days"]), (60, 55))
        self.assertIsNone(build_strain_kwargs("x", doc.format("ciclo_total_dias: 8\n"), "x.md")["cycle_total_days"])
        row = self.strain("X", days=82)
        run(upsert_strains(self.db, [("x", doc.format(""), "x.md")]))
        self.session.refresh(row)
        self.assertEqual((row.cycle_total_days, row.flowering_days), (82, 55))

    @unittest.skipUnless(WIKI.is_dir(), "wiki fora do repositório")
    def test_wiki_pages_with_a_clear_cycle(self):
        found = {}
        for path in WIKI.glob("*.md"):
            kwargs = build_strain_kwargs(path.stem, path.read_text(encoding="utf-8"), path.name)
            if kwargs and kwargs["cycle_total_days"]:
                self.assertEqual(kwargs["strain_type"], "auto")
                found[path.stem] = kwargs["cycle_total_days"]
        self.assertEqual(found, {
            "auto-blue-dream-hso": 75, "ripleys-og-mephisto": 70, "bubba-kush-auto-hso": 75, "black-domina-xxl": 90,
            "purple-punch-auto-barneys-farm": 60, "glue-gelato-auto-barneys-farm": 70, "k-mintz-auto-ripper-seeds": 70})

    def test_old_admin_panel_does_not_erase_the_cycle(self):
        self.app.include_router(admin_strains.router, prefix="/admin")
        self.app.dependency_overrides[require_admin_token] = lambda: None
        row = self.strain()
        url = f"/admin/strains/{row.id}"
        self.assertEqual(self.api.put(url, json={"name": "Dream Auto"}).json()["cycle_total_days"], 75)
        self.assertEqual(self.api.put(url, json={"name": "Dream Auto", "cycle_total_days": 80}).json()["cycle_total_days"], 80)
        self.assertIsNone(self.api.put(url, json={"name": "Dream Auto", "cycle_total_days": None}).json()["cycle_total_days"])
        self.assertEqual(self.api.put(url, json={"name": "Dream Auto", "cycle_total_days": 10}).status_code, 422)


class AsyncSessionTests(unittest.TestCase):
    """Sessão assíncrona de verdade: uma falha no registro não pode expirar a planta da resposta."""

    def test_requests_survive_with_and_without_a_logging_failure(self):
        async def scenario():
            engine = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool)
            sessions = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
            tables = [m.__table__ for m in (User, Grow, Plant, GrowEvent, EnvironmentReading, SensorDevice, SensorReading,
                                            Pot, Strain, BobChange, BobRecommendation, BobAnomaly)]
            async with engine.begin() as conn:
                await conn.run_sync(lambda c: Base.metadata.create_all(c, tables=tables))
            async with sessions() as db:
                user = User(id=uuid.uuid4(), email="a@example.test", username="a")
                grow = Grow(id=uuid.uuid4(), user_id=user.id, name="Sala", start_date=brazil_today())
                strain = Strain(id=uuid.uuid4(), name="Dream Auto", slug="dream-auto", source_file="x.md",
                                strain_type="auto", cycle_total_days=75)
                db.add(user)
                await db.flush()
                db.add_all([grow, strain])
                await db.commit()

            app = FastAPI()
            app.include_router(plants.router, prefix="/plants")

            async def session():
                async with sessions() as db:
                    yield db
            app.dependency_overrides[get_db] = session
            app.dependency_overrides[get_current_user] = lambda: user
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
                created = await api.post("/plants", json={
                    "display_name": "Lua", "strain_name": "Dream Auto", "strain_type": "auto", "grow_id": str(grow.id),
                    "germination_date": brazil_today().isoformat()})
                self.assertEqual(created.status_code, 201, created.text)
                url = f"/plants/{created.json()['id']}"
                detail = (await api.get(url)).json()
                self.assertEqual(detail["last_bobby_change"]["new_label"], "75 dias")
                confirm = f"{url}/phase-proposal/{detail['phase_proposal']['id']}/confirm"
                for _ in range(2):
                    confirmed = await api.post(confirm)
                    self.assertEqual(confirmed.status_code, 200, confirmed.text)
                    self.assertEqual((confirmed.json()["current_phase"], len(confirmed.json()["events"])), ("germination", 1))
                real = bobby_changes._refresh_grow

                async def broken(db, *args):
                    await real(db, *args)
                    await db.execute(text("SELECT * FROM tabela_que_nao_existe"))
                with patch.object(bobby_changes, "_refresh_grow", new=broken), self.assertLogs(bobby_changes.logger):
                    for response in (
                        await api.patch(url, json={"pot_label": "Vaso 1"}),
                        await api.post(f"{url}/events", json={"event_type": "veg", "event_date": "2026-12-01T15:00:00Z"}),
                    ):
                        self.assertIn(response.status_code, (200, 201), response.text)
                body = (await api.get(url)).json()
                self.assertEqual((body["pot_label"], body["current_phase"], len(body["events"])), ("Vaso 1", "veg", 2))
            await engine.dispose()

        run(scenario())


if __name__ == "__main__":
    unittest.main()

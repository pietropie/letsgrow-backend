"""Item 34: lista de strains com foto no campo "Variedade" (/strains/search, /strains/match e resumo da planta)."""
import unittest
import uuid
from datetime import datetime, timezone
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.api.v1 import diary, plants, strains
from app.models.event import GrowEvent
from app.models.strain import Strain
from test_home_suggestions import HomeBase


def signed(bucket, key):
    return f"https://s3/{bucket}/{key}"


class StrainListTests(HomeBase):
    def setUp(self):
        super().setUp()
        self.app.include_router(strains.router, prefix="/strains")
        self.app.include_router(diary.router, prefix="/diary")
        self.api = TestClient(self.app)
        self.addCleanup(self.api.close)
        self.enterContext(patch("app.services.storage.presign_download", side_effect=signed))
        self.steps()

    def strain(self, name, *, image=None, aliases=None):
        row = Strain(id=uuid.uuid4(), name=name, slug=name.lower().replace(" ", "-"), image_url=image,
                     aliases=aliases, source_file=f"strains/{name}.md")
        self.session.add(row)
        self.session.commit()
        return row

    def search(self, **params):
        response = self.api.get("/strains/search", params=params)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    # ── /strains/search ──────────────────────────────────────────────────────

    def test_search_without_q_lists_every_strain_by_name_with_ready_image(self):
        self.strain("Gelato", image="g1/cover.jpg")
        self.strain("amnesia Haze")
        for i in range(12):
            self.strain(f"Zeta {i:02d}")
        body = self.search()
        self.assertEqual(len(body), 14)  # sem q: todas, não só 10
        self.assertEqual([b["name"] for b in body[:2]], ["amnesia Haze", "Gelato"])  # ordem sem caixa
        gelato = body[1]
        self.assertEqual(gelato["image_url"], "https://s3/strain-images/g1/cover.jpg")
        self.assertEqual(gelato["slug"], "gelato")
        self.assertIsNone(body[0]["image_url"])  # strain sem foto
        self.assertEqual(set(gelato), {"id", "name", "strain_type", "genetics", "slug", "image_url"})
        self.assertEqual(len(self.search(limit=3)), 3)
        self.assertEqual(self.search(q="   "), body)

    def test_search_with_q_keeps_old_behaviour_and_adds_image(self):
        for i in range(12):
            self.strain(f"Kush {i:02d}")
        self.strain("Gelato", image="g1/cover.jpg", aliases=["Gelato #33"])
        self.assertEqual(len(self.search(q="kush")), 10)  # limite padrão continua 10 com q
        hit = self.search(q="#33")
        self.assertEqual([h["name"] for h in hit], ["Gelato"])
        self.assertEqual(hit[0]["image_url"], "https://s3/strain-images/g1/cover.jpg")
        self.assertEqual(self.search(q="nada-disso"), [])

    def test_search_limit_bounds(self):
        self.assertEqual(self.api.get("/strains/search", params={"limit": 301}).status_code, 422)
        self.assertEqual(self.api.get("/strains/search", params={"limit": 0}).status_code, 422)

    def test_legacy_external_image_url_passes_through_and_failed_sign_is_null(self):
        self.strain("Externa", image="https://cdn.example/x.jpg")
        self.strain("Quebrada", image="k/cover.jpg")
        with patch("app.services.storage.presign_download", side_effect=RuntimeError("minio fora")):
            body = {b["name"]: b["image_url"] for b in self.search()}
        self.assertEqual(body["Externa"], "https://cdn.example/x.jpg")
        self.assertIsNone(body["Quebrada"])

    # ── /strains/match ───────────────────────────────────────────────────────

    def test_match_returns_a_usable_image_url(self):
        self.strain("Gelato", image="g1/cover.jpg", aliases=["Gelato 33"])
        for name in ("gelato", "Gelato 33"):
            with self.subTest(name=name):
                response = self.api.get("/strains/match", params={"name": name})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["image_url"], "https://s3/strain-images/g1/cover.jpg")

    def test_match_without_image_and_unknown_strain(self):
        self.strain("Sem Foto")
        self.assertIsNone(self.api.get("/strains/match", params={"name": "sem foto"}).json()["image_url"])
        self.assertEqual(self.api.get("/strains/match", params={"name": "Inexistente"}).status_code, 404)

    # ── resumo da planta ─────────────────────────────────────────────────────

    def summary(self):
        response = self.api.get("/plants/summaries")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()[str(self.plant.id)]

    def set_plant_strain(self, name):
        self.plant.strain_name = name
        self.session.commit()

    def test_plant_summary_finds_the_image_by_exact_alias(self):
        self.strain("Gelato", image="g1/cover.jpg", aliases=["Gelato #33", "Larry Bird"])
        self.set_plant_strain("  larry bird ")
        self.assertEqual(self.summary()["strain_image_url"], "https://s3/strain-images/g1/cover.jpg")

    def test_plant_summary_never_uses_partial_matches(self):
        self.strain("Gelato", image="g1/cover.jpg", aliases=["Gelato #33"])
        for name in ("Gelat", "Gelato #33 Auto", "Gel"):
            with self.subTest(name=name):
                self.set_plant_strain(name)
                self.assertIsNone(self.summary()["strain_image_url"])

    def test_plant_summary_prefers_the_exact_name_over_an_alias(self):
        self.strain("Blue Dream", image="bd/cover.jpg")
        self.strain("Outra", image="o/cover.jpg", aliases=["blue dream"])
        self.set_plant_strain("BLUE DREAM")
        self.assertEqual(self.summary()["strain_image_url"], "https://s3/strain-images/bd/cover.jpg")

    def test_plant_summary_without_image_or_outside_the_base(self):
        self.strain("Sem Foto", aliases=["sf"])
        for name in ("sf", "Fora da Base"):
            with self.subTest(name=name):
                self.set_plant_strain(name)
                self.assertIsNone(self.summary()["strain_image_url"])

    # ── diário: mesma regra do resumo ────────────────────────────────────────

    def diary_image(self):
        if not getattr(self, "_diary_event", None):
            self._diary_event = GrowEvent(id=uuid.uuid4(), plant_id=self.plant.id, event_type="note",
                                          event_date=datetime.now(timezone.utc))
            self.session.add(self._diary_event)
            self.session.commit()
        response = self.api.get("/diary")
        self.assertEqual(response.status_code, 200, response.text)
        entries = [e for e in response.json() if e["plant_id"] == str(self.plant.id)]
        self.assertTrue(entries)
        return entries[0]["strain_image_url"]

    def test_diary_uses_the_same_name_then_alias_rule_as_the_summary(self):
        self.strain("Gelato", image="g1/cover.jpg", aliases=["Larry Bird"])
        self.strain("Sem Foto")
        cases = {
            " gelato ": "https://s3/strain-images/g1/cover.jpg",
            "LARRY BIRD": "https://s3/strain-images/g1/cover.jpg",
            "Gelat": None,
            "Sem Foto": None,
            "Fora da Base": None,
        }
        for name, expected in cases.items():
            with self.subTest(name=name):
                self.set_plant_strain(name)
                self.assertEqual(self.diary_image(), expected)
                self.assertEqual(self.summary()["strain_image_url"], expected)


if __name__ == "__main__":
    unittest.main()

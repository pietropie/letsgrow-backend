import unittest
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.v1 import landing
from app.config import settings
from app.database import get_db
from app.models.base import Base
from app.models.landing import LandingLead, LandingPage

ADMIN = {"X-Admin-Token": "landing-admin-test"}


class LandingTests(unittest.TestCase):
    def setUp(self):
        engine = create_async_engine("sqlite+aiosqlite://")
        session = async_sessionmaker(engine, expire_on_commit=False)

        @asynccontextmanager
        async def lifespan(_app):
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all, tables=[LandingPage.__table__, LandingLead.__table__])
            yield
            await engine.dispose()

        async def database():
            async with session() as db:
                yield db

        app = FastAPI(lifespan=lifespan)
        app.include_router(landing.public_router)
        app.include_router(landing.admin_router, prefix="/admin")
        app.dependency_overrides[get_db] = database
        self.enterContext(patch.object(settings, "ADMIN_TOKEN", ADMIN["X-Admin-Token"]))
        self.redis = AsyncMock()
        self.redis.eval.return_value = 1
        self.enterContext(patch.object(landing, "_get_redis", return_value=self.redis))
        self.client = self.enterContext(TestClient(app))

    def test_content_publication_requires_admin_and_rejects_stale_revision(self):
        initial = self.client.get("/landing").json()
        self.assertEqual(initial["revision"], 0)
        self.assertNotIn("email", initial)
        content = initial["content"]
        self.assertTrue(content["plans_visible"])
        self.assertEqual(content["hero_accent"], "Mais flores.")
        content.update(
            seo_title="Cultivo organizado | LetsGrow",
            shop_visible=False,
            plans_visible=False,
            plans_title="Planos sob medida",
            showcase_title="Prints do app",
        )
        payload = {"revision": 0, "content": content}
        self.assertEqual(self.client.put("/admin/landing", json=payload).status_code, 403)
        published = self.client.put("/admin/landing", json=payload, headers=ADMIN)
        self.assertEqual(published.status_code, 200, published.text)
        self.assertEqual(published.json()["revision"], 1)
        self.assertEqual(self.client.get("/landing").json()["content"], content)
        self.assertEqual(self.client.put("/admin/landing", json=payload, headers=ADMIN).status_code, 409)
        payload["revision"] = 1
        content["hero_title"] = "Acompanhe suas plantas."
        second = self.client.put("/admin/landing", json=payload, headers=ADMIN)
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(self.client.get("/landing").json()["revision"], 2)

    def test_leads_require_consent_and_keep_one_opt_in_per_email_and_interest(self):
        payload = {
            "email": "Grower@Example.com",
            "interests": ["app", "sensores"],
            "consent": True,
            "utm": {"utm_source": "campanha-teste"},
        }
        self.assertEqual(self.client.post("/landing/leads", json={**payload, "consent": False}).status_code, 422)
        self.assertEqual(self.client.post("/landing/leads", json={**payload, "email": "not-an-email"}).status_code, 422)
        self.assertEqual(self.client.post("/landing/leads", json={**payload, "website": "spam"}).status_code, 204)
        self.assertEqual(self.client.get("/admin/landing/leads", headers=ADMIN).json()["total"], 0)
        self.assertEqual(self.client.post("/landing/leads", json=payload).status_code, 204)
        repeated = {**payload, "email": "grower@example.com", "utm": {"utm_source": "outra"}}
        self.assertEqual(self.client.post("/landing/leads", json=repeated).status_code, 204)
        self.assertEqual(self.client.get("/admin/landing/leads").status_code, 403)
        all_leads = self.client.get("/admin/landing/leads?limit=1", headers=ADMIN).json()
        self.assertEqual(all_leads["total"], 2)
        self.assertEqual(len(all_leads["items"]), 1)
        sensors = self.client.get("/admin/landing/leads?interest=sensores", headers=ADMIN).json()
        self.assertEqual(sensors["total"], 1)
        lead = sensors["items"][0]
        self.assertEqual(lead["email"], "grower@example.com")
        self.assertEqual(lead["utm"]["utm_source"], "campanha-teste")
        self.assertEqual(lead["consent_version"], landing.CONSENT_VERSION)
        removal = {"email": lead["email"].upper(), "interest": lead["interest"]}
        self.assertEqual(self.client.request("DELETE", "/admin/landing/leads", json=removal).status_code, 403)
        self.assertEqual(self.client.request("DELETE", "/admin/landing/leads", json=removal, headers=ADMIN).status_code, 204)
        self.assertEqual(self.client.get("/admin/landing/leads", headers=ADMIN).json()["total"], 1)

    def test_over_capacity_returns_retry_after_without_storing_lead(self):
        self.redis.eval.return_value = landing.LEAD_WINDOW_LIMIT + 1
        response = self.client.post("/landing/leads", json={
            "email": "grower@example.com", "interests": ["app"], "consent": True,
        })
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.headers["Retry-After"], "60")
        self.assertEqual(self.client.get("/admin/landing/leads", headers=ADMIN).json()["total"], 0)

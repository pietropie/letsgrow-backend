"""Respostas do onboarding (UX item 31) no perfil: PATCH /users/me e de volta no GET."""
import unittest

from fastapi import FastAPI
from fastapi.testclient import TestClient

import test_sem_api as sem
from app.api.v1 import auth, users
from app.database import get_db


class OnboardingAnswersTests(sem.Base_):
    def setUp(self):
        super().setUp()
        app = FastAPI()
        app.include_router(auth.router, prefix="/auth")
        app.include_router(users.router, prefix="/users")
        app.dependency_overrides[sem.get_current_user] = lambda: self.current
        app.dependency_overrides[get_db] = lambda: self.db
        self.api = TestClient(app)
        self.addCleanup(self.api.close)

    def profile(self):
        response = self.api.get("/users/me")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_new_accounts_start_without_answers(self):
        body = self.profile()
        self.assertEqual((body["grow_experience"], body["grow_goal"], body["hub_interest"]), (None, None, None))

    def test_answers_are_saved_and_returned_by_both_profile_routes(self):
        response = self.api.patch("/users/me", json={
            "grow_experience": "iniciante", "grow_goal": "registrar_cultivo", "hub_interest": "quero_conhecer"})
        self.assertEqual(response.status_code, 200, response.text)
        expected = ("iniciante", "registrar_cultivo", "quero_conhecer")
        self.assertEqual(tuple(response.json()[k] for k in ("grow_experience", "grow_goal", "hub_interest")), expected)
        self.assertEqual(tuple(self.profile()[k] for k in ("grow_experience", "grow_goal", "hub_interest")), expected)
        self.assertEqual(self.api.get("/auth/me").json()["grow_goal"], "registrar_cultivo")

    def test_partial_update_and_null_clears(self):
        self.api.patch("/users/me", json={"grow_experience": "algum", "grow_goal": "aprender_basico", "hub_interest": "tenho"})
        self.api.patch("/users/me", json={"hub_interest": "agora_nao"})  # só o Hub muda
        body = self.profile()
        self.assertEqual((body["grow_experience"], body["grow_goal"], body["hub_interest"]),
                         ("algum", "aprender_basico", "agora_nao"))
        self.api.patch("/users/me", json={"grow_goal": None})
        self.assertIsNone(self.profile()["grow_goal"])
        self.assertEqual(self.profile()["grow_experience"], "algum")
        self.api.patch("/users/me", json={"full_name": "Dona"})  # outro campo não apaga as respostas
        self.assertEqual(self.profile()["hub_interest"], "agora_nao")

    def test_values_outside_the_list_are_refused(self):
        for body in ({"grow_experience": "expert"}, {"grow_goal": "vender"}, {"hub_interest": "talvez"},
                     {"grow_experience": ""}):
            with self.subTest(body=body):
                self.assertEqual(self.api.patch("/users/me", json=body).status_code, 422)
        self.assertIsNone(self.profile()["grow_experience"])


if __name__ == "__main__":
    unittest.main()

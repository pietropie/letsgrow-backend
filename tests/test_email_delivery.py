"""E-mails do item 32 do UX: remetente, assuntos e prévias do Figma, layout leve e texto simples."""
import asyncio
import re
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.config import Settings, settings
from app.services import email

ASSETS = "https://api.letsgrowapp.com.br/email-assets"


class EmailDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(settings, "RESEND_API_KEY", "re_teste"))
        self.enterContext(patch.object(settings, "RESEND_FROM_EMAIL", "LetsGrow <ola@updates.letsgrowapp.com.br>"))
        self.enterContext(patch.object(settings, "EMAIL_ASSETS_URL", ASSETS))
        self.sent = self.enterContext(patch("app.services.email.resend.Emails.send"))

    def payload(self):
        self.assertEqual(self.sent.call_count, 1)
        return self.sent.call_args.args[0]

    def assert_light_layout(self, sent, *, preheader, images=2):
        page = sent["html"]
        self.assertIn(preheader, page)  # prévia escondida no topo
        self.assertIn("max-width:600px", page)
        self.assertNotIn("<svg", page.lower())
        self.assertNotIn("<style", page.lower())  # só CSS inline
        self.assertNotIn("prefers-color-scheme", page)  # sem tema escuro próprio
        imgs = re.findall(r"<img [^>]+>", page)
        self.assertEqual(len(imgs), images)
        for img in imgs:
            self.assertRegex(img, r'alt="[^"]+"')
            self.assertIn(f'src="{ASSETS}/', img)
        self.assertIn(f'src="{ASSETS}/logo-letsgrow.png"', page)
        self.assertIn('alt="LetsGrow"', page)
        self.assertNotIn(">LETSGROW<", page)
        self.assertIn('href="https://letsgrowapp.com.br"', page)
        self.assertTrue(sent["text"].strip())
        self.assertNotIn("<", sent["text"].replace("<2>", ""))

    def test_default_sender_and_assets_url(self):
        self.assertEqual(Settings.model_fields["RESEND_FROM_EMAIL"].default, "LetsGrow <ola@updates.letsgrowapp.com.br>")
        self.assertEqual(Settings.model_fields["EMAIL_ASSETS_URL"].default, ASSETS)

    def test_e1_verification(self):
        asyncio.run(email.send_verification_email("ana@example.test", "Ana", "482913"))
        sent = self.payload()
        self.assertEqual(sent["from"], "LetsGrow <ola@updates.letsgrowapp.com.br>")
        self.assertEqual(sent["subject"], "Seu código do LetsGrow")
        self.assert_light_layout(sent, preheader="Use o código em até 15 minutos para confirmar seu e-mail.")
        self.assertIn("bobby-calmo.png", sent["html"])
        self.assertEqual(sum(f">{d}</td>" in sent["html"] for d in "482913"), 6)  # 6 células em texto
        self.assertIn("482913", sent["text"])
        self.assertIn("Oi, Ana. Digite este código no app para terminar o cadastro.", sent["text"])
        self.assertIn("Você recebeu este e-mail porque alguém criou uma conta", sent["text"])

    def test_e1_without_name_and_escapes_it(self):
        asyncio.run(email.send_verification_email("a@example.test", "", "111111"))
        self.assertIn("Oi. Digite este código", self.payload()["text"])
        self.sent.reset_mock()
        asyncio.run(email.send_verification_email("a@example.test", "<b>x</b>", "111111"))
        self.assertNotIn("<b>x</b>", self.payload()["html"])

    def test_e2_welcome(self):
        asyncio.run(email.send_welcome_email("ana@example.test", "Ana"))
        sent = self.payload()
        self.assertEqual(sent["subject"], "Sua conta no LetsGrow está pronta")
        self.assert_light_layout(sent, preheader="Seu painel está montado. O primeiro passo é uma nota com foto.")
        self.assertIn("bobby-feliz.png", sent["html"])
        self.assertIn("Que bom ter você aqui, Ana.", sent["text"])
        self.assertIn(f"ABRIR O LETSGROW: {settings.WEB_APP_URL}", sent["text"])

    def test_e2_skipped_without_api_key(self):
        with patch.object(settings, "RESEND_API_KEY", ""):
            asyncio.run(email.send_welcome_email("ana@example.test", "Ana"))
        self.sent.assert_not_called()

    def test_e3_password_reset(self):
        asyncio.run(email.send_password_reset_email("ana@example.test", "705218"))
        sent = self.payload()
        self.assertEqual(sent["subject"], "Código para redefinir sua senha")
        self.assert_light_layout(sent, preheader="Vale por 15 minutos. Se não foi você, sua senha continua a mesma.")
        self.assertIn("705218", sent["text"])
        self.assertIn("Sua senha atual continua valendo.", sent["text"])

    def test_e4_support_receipt(self):
        asyncio.run(email.send_support_receipt("ana@example.test", subject="Sensor sem leitura"))
        sent = self.payload()
        self.assertEqual(sent["subject"], "Recebemos sua mensagem")
        self.assert_light_layout(sent, preheader="A resposta chega neste mesmo e-mail. Assunto: Sensor sem leitura")
        self.assertIn("Sensor sem leitura", sent["text"])

    def test_e5_support_inbox(self):
        asyncio.run(email.send_support_to_inbox(
            "suporte@example.test", message_id="m1", user_email="ana@example.test",
            subject="Rega & luz", message="linha 1\nlinha <2>", account="u1 · free",
            sent_at=datetime(2026, 12, 12, 17, 32, tzinfo=timezone.utc)))
        sent = self.payload()
        self.assertEqual(sent["subject"], "[Suporte] Rega & luz")
        self.assertEqual(sent["reply_to"], "ana@example.test")
        self.assert_light_layout(sent, preheader="De ana@example.test · responda direto para a pessoa", images=1)
        self.assertNotIn("Precisa de ajuda?", sent["text"])
        self.assertIn("linha 1\nlinha <2>", sent["text"])
        self.assertIn("12 dez 2026 · 14:32", sent["text"])
        self.assertIn("u1 · free", sent["text"])
        self.assertNotIn("linha <2>", sent["html"])

    def test_e6_export_has_no_download_link(self):
        asyncio.run(email.send_export_ready("ana@example.test", expires_at=datetime(2026, 12, 19, 15, tzinfo=timezone.utc)))
        sent = self.payload()
        self.assertEqual(sent["subject"], "Sua cópia dos dados está pronta")
        self.assert_light_layout(
            sent, preheader="Baixe pelo app até 19 de dezembro. Por segurança, não há link neste e-mail.")
        self.assertIn("DISPONÍVEL ATÉ 19 DEZ 2026", sent["html"].upper())
        links = set(re.findall(r'href="([^"]+)"', sent["html"]))
        self.assertEqual(links, {settings.WEB_APP_URL, "https://letsgrowapp.com.br"})

    def test_e7_deletion_scheduled(self):
        asyncio.run(email.send_deletion_scheduled("ana@example.test", scheduled_for=datetime(2027, 1, 11, 15, tzinfo=timezone.utc)))
        sent = self.payload()
        self.assertEqual(sent["subject"], "Pedido de exclusão da sua conta")
        self.assert_light_layout(
            sent, preheader="A exclusão acontece em 11 de janeiro. Até lá, dá para cancelar no app.")
        self.assertIn("Sua conta será excluída em 11 jan 2027", sent["text"])
        self.assertIn("ENTRAR E CANCELAR", sent["text"])

    def test_e8_deletion_completed(self):
        asyncio.run(email.send_deletion_completed("ana@example.test"))
        sent = self.payload()
        self.assertEqual(sent["subject"], "Sua conta foi excluída")
        self.assert_light_layout(sent, preheader="Ambientes, plantas, registros e fotos foram apagados.")
        self.assertIn("Conversas e memória do Bobby", sent["text"])

    def test_verification_without_api_key_still_fails_loudly(self):
        with patch.object(settings, "RESEND_API_KEY", ""):
            with self.assertRaises(RuntimeError):
                asyncio.run(email.send_verification_email("ana@example.test", "", "1"))


class EmailAssetsTests(unittest.TestCase):
    def test_bobby_images_are_served_and_small(self):
        from app.main import create_app

        folder = Path(email.__file__).resolve().parent.parent / "static" / "email"
        client = TestClient(create_app())  # sem "with": não sobe MinIO nem MQTT
        self.addCleanup(client.close)
        for name in ("logo-letsgrow.png", "bobby-calmo.png", "bobby-lendo.png", "bobby-feliz.png"):
            with self.subTest(name=name):
                self.assertLess((folder / name).stat().st_size, 20_000)
                response = client.get(f"/email-assets/{name}")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers["content-type"], "image/png")
        self.assertEqual(client.get("/email-assets/%2e%2e/config.py").status_code, 404)


if __name__ == "__main__":
    unittest.main()

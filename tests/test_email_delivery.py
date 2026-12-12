"""Entrega dos e-mails: remetente sem no-reply, parte em texto simples e assuntos em português."""
import asyncio
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from app.config import Settings, settings
from app.services import email


class EmailDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(settings, "RESEND_API_KEY", "re_teste"))
        self.enterContext(patch.object(settings, "RESEND_FROM_EMAIL", "LetsGrow <ola@updates.letsgrowapp.com.br>"))
        self.sent = self.enterContext(patch("app.services.email.resend.Emails.send"))

    def payload(self):
        self.assertEqual(self.sent.call_count, 1)
        return self.sent.call_args.args[0]

    def test_default_sender_has_a_display_name_and_no_no_reply(self):
        default = Settings.model_fields["RESEND_FROM_EMAIL"].default
        self.assertEqual(default, "LetsGrow <ola@updates.letsgrowapp.com.br>")
        self.assertNotIn("no-reply", default)

    def test_verification_has_plain_text_with_the_code(self):
        asyncio.run(email.send_verification_email("dona@example.test", "Dona", "482913"))
        sent = self.payload()
        self.assertEqual(sent["from"], "LetsGrow <ola@updates.letsgrowapp.com.br>")
        self.assertEqual(sent["subject"], "Confirme seu e-mail no LetsGrow")
        self.assertIn("482913", sent["html"])
        self.assertIn("482913", sent["text"])
        self.assertIn("Olá, Dona!", sent["text"])
        self.assertIn("código", sent["text"])
        self.assertIn("válido por 15 minutos", sent["text"])
        self.assertNotIn("<", sent["text"])

    def test_password_reset_has_plain_text_with_the_code(self):
        asyncio.run(email.send_password_reset_email("dona@example.test", "105577"))
        sent = self.payload()
        self.assertEqual(sent["subject"], "Redefinição de senha no LetsGrow")
        self.assertIn("105577", sent["text"])
        self.assertIn("não será alterada", sent["text"])

    def test_welcome_has_plain_text_and_does_not_ask_for_replies(self):
        asyncio.run(email.send_welcome_email("dona@example.test", "Dona"))
        sent = self.payload()
        self.assertIn("Sua conta está confirmada", sent["text"])
        self.assertNotIn("responder este e-mail", sent["text"])

    def test_welcome_is_skipped_without_api_key(self):
        with patch.object(settings, "RESEND_API_KEY", ""):
            asyncio.run(email.send_welcome_email("dona@example.test", "Dona"))
        self.sent.assert_not_called()

    def test_every_other_send_carries_plain_text(self):
        asyncio.run(email.send_export_ready("dona@example.test", expires_at=datetime(2026, 12, 20, 15, tzinfo=timezone.utc)))
        sent = self.payload()
        self.assertIn("Cópia dos seus dados", sent["text"])
        self.assertIn("20/12/2026", sent["text"])

    def test_text_unescapes_user_content_and_keeps_reply_to(self):
        asyncio.run(email.send_support_to_inbox(
            "suporte@example.test", message_id="m1", user_email="dona@example.test",
            subject="Rega & luz", message="linha 1\nlinha <2>"))
        sent = self.payload()
        self.assertEqual(sent["reply_to"], "dona@example.test")
        self.assertIn("Rega & luz", sent["text"])
        self.assertIn("linha 1\nlinha <2>", sent["text"])

    def test_verification_without_api_key_still_fails_loudly(self):
        with patch.object(settings, "RESEND_API_KEY", ""):
            with self.assertRaises(RuntimeError):
                asyncio.run(email.send_verification_email("dona@example.test", "", "1"))


if __name__ == "__main__":
    unittest.main()

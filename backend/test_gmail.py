"""Offline regression tests. Run with python -m unittest test_gmail from backend."""
import os
import unittest
from unittest.mock import AsyncMock, Mock, patch

from cryptography.fernet import Fernet
from google.auth.exceptions import RefreshError

with patch.dict(os.environ, MONGODB_URI="mongodb://localhost:27017",
                ENCRYPTION_KEY=Fernet.generate_key().decode(), GEMINI_API_KEY="test"):
    import db
    import gemini
    import gmail_handler as gmail


class GmailTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        config = '{"web":{"client_id":"test","client_secret":"test","token_uri":"https://example.com"}}'
        self.enterContext(patch.dict(os.environ, GOOGLE_CREDENTIALS_JSON=config))
        self.save = self.enterContext(patch.object(gmail, "save_user_tokens", AsyncMock()))
        self.refresh = self.enterContext(patch.object(gmail.Credentials, "refresh", autospec=True))

    async def test_refresh_and_persist(self):
        def refresh(creds, request):
            creds.token = "renewed"
            creds.expiry = gmail.datetime(2099, 1, 1)

        self.refresh.side_effect = refresh
        for expiry in ("2000-01-01T00:00:00Z", "invalid", None):
            tokens = dict(google_access_token="old", google_refresh_token="refresh", token_expiry=expiry)
            creds = await gmail.authenticate_gmail("user", tokens)
            self.assertTrue(creds.valid)
            self.assertEqual(self.save.await_args.kwargs["access_token"], "renewed")
        self.assertEqual(self.refresh.call_count, 3)
        self.assertEqual(self.save.await_count, 3)

    async def test_revoked_or_unreadable(self):
        self.refresh.side_effect = RefreshError("invalid_grant")
        self.assertIsNone(await gmail.authenticate_gmail("user", {"google_refresh_token": "revoked"}))
        self.assertIsNone(db.decrypt_token("bad"))
        self.save.assert_not_awaited()

    async def test_valid_token(self):
        tokens = dict(google_access_token="current", token_expiry="2099-01-01T00:00:00")
        self.assertTrue((await gmail.authenticate_gmail("user", tokens)).valid)
        self.refresh.assert_not_called()

    def test_reply_rules(self):
        human = {"from": "Alex <alex@autocare.example>"}
        self.assertFalse(gmail.should_skip_reply(human, "Can we meet?"))
        for headers in ({"from": "do_not_reply@example.com"}, {"reply-to": "no.reply@example.com"},
                        {"auto-submitted": "auto-generated"}, {"precedence": "bulk"},
                        {"list-unsubscribe": "<mailto:remove@example.com>"}):
            self.assertTrue(gmail.should_skip_reply(human | headers, ""))
        self.assertTrue(gmail.should_skip_reply(human, "Please do not reply to this email."))

    def test_invalid_classification_does_not_authorize_reply(self):
        for text in ("bad json", "{}", '{"should_reply":"false"}'):
            with patch.object(gemini._flash, "generate_content", return_value=Mock(text=text)):
                self.assertIsNone(gemini.categorize_email("subject", "body", "sender"))

import re
from datetime import datetime, timedelta
from unittest.mock import patch

from django.core import mail
from django.test import override_settings
from rest_framework_simplejwt.tokens import RefreshToken

from config.test_utils import PASSWORD, ShopTestCase

NEW_PASSWORD = "An0ther-strong-pass!"
RESET = "/api/accounts/password-reset/"


@override_settings(PASSWORD_RESET_EMAIL_IN_BACKGROUND=False)
class PasswordResetTests(ShopTestCase):
    def request_link(self):
        self.client.post(RESET, {"email": "buyer@example.com"})
        uid, token = re.search(
            r"#uid=([^&]+)&token=(\S+)", mail.outbox[-1].body
        ).groups()
        return {"uid": uid, "token": token}

    def confirm(self, link, password=NEW_PASSWORD):
        return self.client.post(
            RESET + "confirm/", {**link, "new_password": password}
        )

    def test_same_reply_for_known_and_unknown_addresses(self):
        known = self.client.post(RESET, {"email": "BUYER@example.com"})
        unknown = self.client.post(RESET, {"email": "nobody@example.com"})
        self.assertEqual(known.status_code, 200)
        self.assertEqual(known.json(), unknown.json())
        self.assertEqual(len(mail.outbox), 1)

    def test_reset_works_once(self):
        link = self.request_link()
        validate = self.client.post(RESET + "validate/", link)
        self.assertEqual(validate.status_code, 200)
        self.assertEqual(self.confirm(link).status_code, 200)
        self.customer.refresh_from_db()
        self.assertTrue(self.customer.check_password(NEW_PASSWORD))
        self.assertEqual(self.confirm(link, "Th1rd-strong-pass!").status_code, 400)

    def test_expired_and_forged_tokens_are_rejected(self):
        link = self.request_link()
        with patch(
            "django.contrib.auth.tokens.PasswordResetTokenGenerator._now"
        ) as now:
            now.return_value = datetime.now() + timedelta(hours=2)
            self.assertEqual(self.confirm(link).status_code, 400)
        forged = {**link, "token": "abc-def"}
        self.assertEqual(self.confirm(forged).status_code, 400)
        bad_uid = {**link, "uid": "!!!"}
        self.assertEqual(self.confirm(bad_uid).status_code, 400)

    def test_weak_password_is_rejected(self):
        response = self.confirm(self.request_link(), "123")
        self.assertIn("new_password", response.json())

    def test_reset_signs_out_existing_sessions(self):
        refresh = self.client.post(
            "/api/accounts/token/",
            {"username": "buyer", "password": PASSWORD},
        ).json()["refresh"]
        self.confirm(self.request_link())
        response = self.client.post(
            "/api/accounts/token/refresh/", {"refresh": refresh}
        )
        self.assertEqual(response.status_code, 401)

    def test_requests_are_rate_limited(self):
        codes = [
            self.client.post(RESET, {"email": "a@example.com"}).status_code
            for _ in range(6)
        ]
        self.assertEqual(codes, [200] * 5 + [429])

    def test_mail_failure_keeps_the_same_reply(self):
        with patch("accounts.emails.send_mail", side_effect=OSError):
            with self.assertLogs("config.emails", "ERROR"):
                response = self.client.post(RESET, {"email": "buyer@example.com"})
        self.assertEqual(response.status_code, 200)


class LogoutTests(ShopTestCase):
    def tokens(self, username="buyer"):
        return self.client.post(
            "/api/accounts/token/",
            {"username": username, "password": PASSWORD},
        ).json()

    def logout(self, access, refresh):
        return self.client.post(
            "/api/accounts/logout/",
            {"refresh": refresh},
            HTTP_AUTHORIZATION=f"Bearer {access}",
        )

    def test_logout_blacklists_the_refresh_token(self):
        pair = self.tokens()
        self.assertEqual(
            self.logout(pair["access"], pair["refresh"]).status_code, 204
        )
        response = self.client.post(
            "/api/accounts/token/refresh/", {"refresh": pair["refresh"]}
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(
            self.logout(pair["access"], pair["refresh"]).status_code, 400
        )

    def test_invalid_expired_and_foreign_tokens(self):
        mine, theirs = self.tokens(), self.tokens("boss")
        self.assertEqual(self.logout(mine["access"], "junk").status_code, 400)
        self.assertEqual(
            self.logout(mine["access"], theirs["refresh"]).status_code, 400
        )
        expired = RefreshToken.for_user(self.customer)
        expired.set_exp(lifetime=-timedelta(seconds=1))
        self.assertEqual(
            self.logout(mine["access"], str(expired)).status_code, 400
        )

    def test_logout_requires_authentication(self):
        response = self.client.post("/api/accounts/logout/", {"refresh": "x"})
        self.assertEqual(response.status_code, 401)

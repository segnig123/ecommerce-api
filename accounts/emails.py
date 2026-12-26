from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.core.mail import send_mail
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from config.emails import run_in_background, run_safely


def send_password_reset_email(email):
    user = get_user_model().objects.filter(
        email__iexact=email, is_active=True
    ).first()

    if not user or not user.has_usable_password():
        return

    uid = urlsafe_base64_encode(force_bytes(user.pk))
    token = default_token_generator.make_token(user)
    # The fragment is never sent to the frontend host, so it stays out of logs.
    link = f"{settings.FRONTEND_URL}/reset-password#uid={uid}&token={token}"
    minutes = settings.PASSWORD_RESET_TIMEOUT // 60

    send_mail(
        "Reset your AddisMart password",
        f"Hello {user.username},\n\n"
        f"Set a new password here (valid for {minutes} minutes):\n{link}\n\n"
        "If you did not ask for this, you can ignore this e-mail.\n",
        None,
        [user.email],
    )


def request_password_reset(email):
    run = (
        run_in_background
        if settings.PASSWORD_RESET_EMAIL_IN_BACKGROUND
        else run_safely
    )
    run(send_password_reset_email, email)

"""Email the finished EPUB to the user's Send-to-Kindle address via Gmail SMTP."""
from __future__ import annotations
import smtplib
from email.message import EmailMessage
from pathlib import Path

from .config import settings


class DeliveryError(Exception):
    pass


def send_to_kindle(epub_path: Path) -> str:
    if not settings.gmail_address or not settings.gmail_app_password:
        raise DeliveryError(
            "GMAIL_ADDRESS and GMAIL_APP_PASSWORD must be set in .env "
            "(create an app password at https://myaccount.google.com/apppasswords)"
        )
    if not settings.kindle_email:
        raise DeliveryError("KINDLE_EMAIL must be set in .env")

    msg = EmailMessage()
    msg["From"] = settings.gmail_address
    msg["To"] = settings.kindle_email
    msg["Subject"] = epub_path.stem
    msg.set_content(f"{epub_path.name} sent by kindletools.")

    msg.add_attachment(
        epub_path.read_bytes(),
        maintype="application",
        subtype="epub+zip",
        filename=epub_path.name,
    )

    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=60) as smtp:
            smtp.login(settings.gmail_address, settings.gmail_app_password)
            smtp.send_message(msg)
    except smtplib.SMTPAuthenticationError as e:
        raise DeliveryError(
            f"Gmail auth failed: {e.smtp_error.decode(errors='replace') if e.smtp_error else e}"
        ) from e
    except smtplib.SMTPException as e:
        raise DeliveryError(f"SMTP error: {e}") from e

    return settings.kindle_email

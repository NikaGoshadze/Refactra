"""Collect a verified address and send the one-time waitlist invitation."""

import os
import smtplib
import ssl
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime
from email.errors import HeaderParseError
from email.headerregistry import Address
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import formatdate, make_msgid
from html import escape
from typing import Literal
from urllib.parse import unquote, urlsplit

from httpx import Client, HTTPError
from sqlalchemy import update
from sqlalchemy.exc import SQLAlchemyError

from refactra.diagnostics import workflow_log
from refactra.models import UserAccess

DeliveryResult = Literal["sent", "failed", "uncertain"]

_APPROVAL = (
    "Your waitlist request has been approved. You can now use Refactra to plan a refactor, "
    "review the changes, and open a draft pull request when you're ready."
)
_NEXT_STEP = (
    "Sign in with the same GitHub account you used to join the waitlist. "
    "After signing in, choose a repository to get started."
)


def _invitation_html(sign_in_url: str) -> str:
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>You're invited to Refactra</title>
</head>
<body style="margin:0;background:#0d1117;color:#e6edf3;font-family:Arial,sans-serif">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0"
         bgcolor="#0d1117" style="width:100%;background:#0d1117">
    <tr>
      <td align="center" style="padding:24px 12px">
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0"
               bgcolor="#161b22" style="width:100%;max-width:480px;background:#161b22;
               border:1px solid #30363d;border-radius:12px;text-align:left">
          <tr>
            <td style="padding:28px 24px;color:#e6edf3">
              <p style="margin:0 0 24px;font-size:16px;font-weight:bold;line-height:30px">
                <span aria-hidden="true" style="display:inline-block;width:30px;
                      border-radius:7px;background:#e6edf3;color:#0d1117;text-align:center;
                      font: bold 16px/30px monospace;vertical-align:middle">r/</span>
                &nbsp;Refactra
              </p>
              <h1 style="margin:0 0 14px;font-size:28px;line-height:1.2;color:#e6edf3">
                You're invited to Refactra
              </h1>
              <p style="margin:0 0 14px;font-size:16px;line-height:1.55;color:#c9d1d9">
                {_APPROVAL}
              </p>
              <p style="margin:0 0 22px;font-size:16px;line-height:1.55;color:#c9d1d9">
                {_NEXT_STEP}
              </p>
              <a href="{escape(sign_in_url, quote=True)}"
                 style="display:inline-block;padding:12px 16px;background:#238636;color:#fff;
                 border-radius:6px;font-size:16px;line-height:20px;font-weight:bold;
                 text-decoration:none">Sign in to Refactra</a>
            </td>
          </tr>
        </table>
      </td>
    </tr>
  </table>
</body>
</html>"""


def mailbox(value: object) -> str | None:
    if not isinstance(value, str) or not value.isascii() or len(value) > 254:
        return None
    try:
        address = Address(addr_spec=value)
    except (HeaderParseError, ValueError, IndexError):
        return None
    if address.username and address.domain and address.addr_spec == value:
        return value
    return None


def verified_email(access_token: str) -> str | None:
    try:
        with Client(timeout=3, follow_redirects=False, trust_env=False) as github:
            response = github.get(
                "https://api.github.com/user/emails",
                params={"per_page": 100},
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2026-03-10",
                },
            )
            response.raise_for_status()
            addresses = response.json()
    except (HTTPError, ValueError):
        return None
    if not isinstance(addresses, list):
        return None
    for item in addresses:
        if isinstance(item, dict) and item.get("primary") is True and item.get("verified") is True:
            address = mailbox(item.get("email"))
            if address and not address.lower().endswith("@users.noreply.github.com"):
                return address
    return None


def capture_email(session_factory, user_id: int, requested_at: datetime, access_token: str) -> None:
    address = verified_email(access_token)
    if address is None:
        return  # Missing permission or email must not interfere with sign-in.
    try:
        with session_factory.begin() as session:
            session.execute(
                update(UserAccess)
                .where(
                    UserAccess.github_user_id == user_id,
                    UserAccess.requested_at == requested_at,
                    UserAccess.invitation_email.is_(None),
                    (UserAccess.status == "waitlisted")
                    | (
                        (UserAccess.status == "invited")
                        & UserAccess.invitation_delivery.in_(("pending", "failed"))
                    ),
                )
                .values(invitation_email=address)
            )
    except SQLAlchemyError:
        workflow_log("invitation_address_save_failed", warning=True)


@dataclass(frozen=True)
class InvitationMailer:
    sender: str
    host: str
    port: int
    tls: Literal["implicit", "starttls", "local"]
    username: str = field(default="", repr=False)
    password: str = field(default="", repr=False)

    @classmethod
    def from_env(cls) -> "InvitationMailer | None":
        raw_url = os.getenv("REFACTRA_INVITATION_SMTP_URL", "")
        sender = mailbox(os.getenv("REFACTRA_INVITATION_FROM", ""))
        if not raw_url:
            return None
        try:
            url = urlsplit(raw_url)
            if (
                not sender
                or url.scheme not in {"smtp", "smtps"}
                or not url.hostname
                or url.path not in {"", "/"}
                or url.query
                or url.fragment
                or bool(url.username) != bool(url.password)
            ):
                raise ValueError
            tls = "implicit" if url.scheme == "smtps" else "starttls"
            if (
                tls == "starttls"
                and not url.username
                and url.hostname in {"localhost", "127.0.0.1", "::1"}
            ):
                tls = "local"
            port = url.port or (465 if tls == "implicit" else 587)
        except ValueError:
            raise ValueError("Invalid waitlist SMTP URL or sender address.") from None
        return cls(
            sender,
            url.hostname,
            port,
            tls,
            unquote(url.username or ""),
            unquote(url.password or ""),
        )

    def send(self, recipient: str, sign_in_url: str) -> DeliveryResult:
        if mailbox(recipient) is None:
            return "failed"
        message = EmailMessage(policy=SMTP)
        message["From"] = Address(display_name="Refactra", addr_spec=self.sender)
        message["To"] = recipient
        message["Subject"] = "You're invited to Refactra"
        message["Date"] = formatdate(usegmt=True)
        message["Message-ID"] = make_msgid(domain=self.sender.rsplit("@", 1)[1])
        message.set_content(
            f"You're invited to Refactra.\n\n{_APPROVAL}\n\n{_NEXT_STEP}\n\n"
            f"Sign in to Refactra: {sign_in_url}\n"
        )
        message.add_alternative(_invitation_html(sign_in_url), subtype="html")
        smtp = None
        try:
            smtp = (
                smtplib.SMTP_SSL(
                    self.host, self.port, timeout=5, context=ssl.create_default_context()
                )
                if self.tls == "implicit"
                else smtplib.SMTP(self.host, self.port, timeout=5)
            )
            if self.tls == "starttls":
                smtp.starttls(context=ssl.create_default_context())
            if self.username:
                smtp.login(self.username, self.password)
            smtp.ehlo_or_helo_if_needed()
            if smtp.mail(self.sender)[0] != 250 or smtp.rcpt(recipient)[0] not in {250, 251}:
                return "failed"
            try:
                return "sent" if smtp.data(message.as_bytes())[0] == 250 else "failed"
            except smtplib.SMTPDataError:
                return "failed"  # The server explicitly refused the message.
            except OSError:
                return "uncertain"  # The server may have accepted DATA before disconnecting.
        except (OSError, UnicodeError):
            return "failed"
        finally:
            if smtp is not None:
                with suppress(OSError):
                    smtp.close()

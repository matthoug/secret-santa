"""Build and send the Secret Santa announcement emails.

This module owns every email-related concern: template rendering, recipient
addresses, message headers, and the SMTP connection. ``secret_santa.py`` only
decides the giver/receiver pair and calls :func:`send_launch_emails`.
"""

from __future__ import annotations

import html
import re
import smtplib
import ssl
import unicodedata
from datetime import datetime
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid, parseaddr
from pathlib import Path

from env import ENV_FILE, load_env

MAIL_TEMPLATE_FILE = Path(__file__).resolve().with_name("mail.j2")
SMTP_TIMEOUT = 20


def french_month(when: datetime | None = None) -> str:
    months = (
        "janvier",
        "février",
        "mars",
        "avril",
        "mai",
        "juin",
        "juillet",
        "août",
        "septembre",
        "octobre",
        "novembre",
        "décembre",
    )
    when = when or datetime.now()
    return f"{months[when.month - 1]} {when.year}"


MAIL_SECTIONS = ("subject", "text", "html")
SECTION_HEADER = re.compile(r"^===\s*(subject|text|html)\s*===$")


def parse_mail_template(source: str) -> dict[str, str]:
    """Split mail.j2 into its subject, text, and html sections."""
    sections: dict[str, list[str]] = {}
    current: str | None = None

    for raw_line in source.splitlines():
        header = SECTION_HEADER.match(raw_line.strip())
        if header:
            current = header.group(1)
            if current in sections:
                raise RuntimeError(
                    f"duplicate mail template section: {current}"
                )
            sections[current] = []
        elif current is not None:
            sections[current].append(raw_line)
        elif raw_line.strip():
            raise RuntimeError(
                "mail template content must start with a section header "
                "(=== subject ===, === text ===, or === html ===)"
            )

    missing = [name for name in MAIL_SECTIONS if name not in sections]
    if missing:
        raise RuntimeError(
            "missing mail template section(s): " + ", ".join(missing)
        )

    return {
        name: "\n".join(lines).strip("\n")
        for name, lines in sections.items()
    }


def render_mail_template(
    template: str, context: dict[str, str], escape: bool = True
) -> str:
    """Render simple {{ variable }} placeholders in a template section."""

    def replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in context:
            raise RuntimeError(f"unknown mail template variable: {key}")
        value = context[key]
        return html.escape(value) if escape else value

    return re.sub(
        r"{{\s*([A-Za-z_][A-Za-z0-9_]*)\s*}}",
        replace,
        template,
    )


def load_mail_config() -> dict[str, str]:
    config = load_env(ENV_FILE)
    required = (
        "SCW_MAIL_URL",
        "SCW_MAIL_USER",
        "SCW_MAIL_PASSWORD",
        "SCW_SOURCE_MAIL",
    )
    missing = [key for key in required if not config.get(key, "").strip()]
    if missing:
        raise RuntimeError(
            "missing email settings in .env: " + ", ".join(missing)
        )

    source_name, source_email = parseaddr(
        config["SCW_SOURCE_MAIL"].strip()
    )
    if not source_email or "@" not in source_email:
        raise RuntimeError("SCW_SOURCE_MAIL must be a valid email address")

    host = config["SCW_MAIL_URL"].strip()
    host = host.removeprefix("smtp://").removeprefix("smtps://").rstrip("/")
    port = config.get("SCW_MAIL_PORT", "587").strip()
    try:
        int(port)
    except ValueError as exc:
        raise RuntimeError("SCW_MAIL_PORT must be a number") from exc

    config["SCW_MAIL_HOST"] = host
    config["SCW_MAIL_PORT"] = port
    config["SCW_SOURCE_NAME"] = source_name or "Secret Santa"
    config["SCW_SOURCE_EMAIL"] = source_email
    config["DEV_EMAIL_DOMAIN"] = config.get("DEV_EMAIL_DOMAIN", "").strip()
    return config


def email_recipients(
    inventory: dict[str, str], mode: str, dev_domain: str = ""
) -> list[tuple[str, str]]:
    recipients = []
    for name, inventory_email in inventory.items():
        if mode == "dev":
            if not dev_domain:
                raise RuntimeError(
                    "DEV_EMAIL_DOMAIN must be set in .env for --dev"
                )
            ascii_name = (
                unicodedata.normalize("NFKD", name)
                .encode("ascii", "ignore")
                .decode("ascii")
            )
            local_part = re.sub(r"[^a-z0-9]+", "", ascii_name.lower())
            if not local_part:
                raise RuntimeError(
                    f"cannot build a dev email address for {name!r}"
                )
            address = f"santa-{local_part}@{dev_domain}"
        elif mode == "prod":
            _, address = parseaddr(inventory_email.strip())
            if not address or "@" not in address:
                raise RuntimeError(
                    f"invalid inventory email for {name!r}: "
                    f"{inventory_email!r}"
                )
        else:
            raise RuntimeError(f"unknown email mode: {mode}")

        recipients.append((name, address))

    return recipients


def capitalize_first(name: str) -> str:
    """Uppercase the first letter without changing the rest of the name."""
    return name[:1].upper() + name[1:]


def build_email(
    recipient_name: str,
    recipient_email: str,
    giver: str,
    receiver: str,
    month: str,
    config: dict[str, str],
    template: str,
) -> EmailMessage:
    sections = parse_mail_template(template)
    context = {
        "month": month,
        "giver": capitalize_first(giver),
        "receiver": capitalize_first(receiver),
    }
    subject = render_mail_template(
        sections["subject"], context, escape=False
    )
    text_body = render_mail_template(
        sections["text"], context, escape=False
    )
    html_body = render_mail_template(sections["html"], context)

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = formataddr(
        (
            config.get("SCW_SOURCE_NAME", "Secret Santa"),
            config["SCW_SOURCE_EMAIL"],
        )
    )
    message["To"] = formataddr(
        (capitalize_first(recipient_name), recipient_email)
    )
    message["Reply-To"] = config["SCW_SOURCE_EMAIL"]
    message["Date"] = formatdate(localtime=True)
    message["Message-ID"] = make_msgid(
        domain=config["SCW_SOURCE_EMAIL"].split("@", 1)[1]
    )
    message["Auto-Submitted"] = "auto-generated"
    message["X-Auto-Response-Suppress"] = "All"
    message.set_content(text_body)
    message.add_alternative(html_body, subtype="html")
    # MIME-Version belongs on the top-level message, not on each body part.
    for part in message.iter_parts():
        if "MIME-Version" in part:
            del part["MIME-Version"]
    message["Content-Language"] = "fr"
    return message


def send_email_messages(
    messages: list[EmailMessage], config: dict[str, str]
) -> None:
    host = config["SCW_MAIL_HOST"]
    port = int(config["SCW_MAIL_PORT"])
    context = ssl.create_default_context()
    server = None

    try:
        if port == 465:
            server = smtplib.SMTP_SSL(
                host, port, timeout=SMTP_TIMEOUT, context=context
            )
        else:
            server = smtplib.SMTP(host, port, timeout=SMTP_TIMEOUT)
            server.ehlo()
            server.starttls(context=context)
            server.ehlo()

        server.login(
            config["SCW_MAIL_USER"],
            config["SCW_MAIL_PASSWORD"],
        )
        for message in messages:
            server.send_message(message)
    finally:
        if server is not None:
            try:
                server.quit()
            except (smtplib.SMTPException, OSError):
                pass


def send_launch_emails(
    inventory: dict[str, str],
    mode: str,
    giver: str,
    receiver: str,
) -> int:
    """Send the announcement to every participant and return the count."""
    config = load_mail_config()
    try:
        template = MAIL_TEMPLATE_FILE.read_text(encoding="utf-8")
    except OSError as exc:
        raise RuntimeError(
            f"cannot read {MAIL_TEMPLATE_FILE}: {exc}"
        ) from exc

    recipients = email_recipients(
        inventory, mode, config.get("DEV_EMAIL_DOMAIN", "")
    )
    month = french_month()
    messages = [
        build_email(
            name,
            address,
            giver,
            receiver,
            month,
            config,
            template,
        )
        for name, address in recipients
    ]
    send_email_messages(messages, config)
    return len(messages)

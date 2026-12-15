from __future__ import annotations

import json
import os
import random
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import getaddresses
from io import StringIO
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import secret_santa as ss
import send_emails

PEOPLE = ["A", "B", "C", "D", "E"]
INVENTORY = "".join(
    f"{person}: {person.lower()}@example.com\n" for person in PEOPLE
)

# Fixed clock values: December is a normal Secret Santa month, January is
# the first skipped birthday month.
DECEMBER_MORNING = datetime(2026, 12, 1, 10, 0, 0)
JANUARY_MORNING = datetime(2027, 1, 1, 10, 0, 0)


def fake_clock(moment: datetime) -> MagicMock:
    """Replacement for the datetime class, pinned to a fixed moment."""
    clock = MagicMock()
    clock.now.side_effect = lambda tz=None: moment.replace(tzinfo=tz)
    return clock


class CooldownTests(unittest.TestCase):
    def test_first_launch_returns_two_different_people(self) -> None:
        launch, giver, receiver = ss.choose_pair(
            PEOPLE, [], random.Random(1)
        )

        self.assertEqual(launch, 1)
        self.assertIn(giver, PEOPLE)
        self.assertIn(receiver, PEOPLE)
        self.assertNotEqual(giver, receiver)

    def test_giver_is_blocked_for_two_launches(self) -> None:
        history = [{"launch": 1, "giver": "A", "receiver": "B"}]

        self.assertEqual(
            ss.blocked_people(history, 2, "giver", ss.GIVER_COOLDOWN),
            {"A"},
        )
        self.assertEqual(
            ss.blocked_people(history, 3, "giver", ss.GIVER_COOLDOWN),
            {"A"},
        )
        # Launch 1 is now three launches ago, so A is free again.
        self.assertEqual(
            ss.blocked_people(history, 4, "giver", ss.GIVER_COOLDOWN),
            set(),
        )

    def test_receiver_is_blocked_for_two_launches(self) -> None:
        history = [{"launch": 1, "giver": "A", "receiver": "B"}]

        self.assertEqual(
            ss.blocked_people(history, 2, "receiver", ss.RECEIVER_COOLDOWN),
            {"B"},
        )
        self.assertEqual(
            ss.blocked_people(history, 3, "receiver", ss.RECEIVER_COOLDOWN),
            {"B"},
        )
        # Launch 1 is now three launches ago, so B can receive again.
        self.assertEqual(
            ss.blocked_people(history, 4, "receiver", ss.RECEIVER_COOLDOWN),
            set(),
        )

    def test_choices_respect_all_cooldowns(self) -> None:
        history: list[dict] = []

        for launch in range(1, 31):
            _, giver, receiver = ss.choose_pair(
                PEOPLE, history, random.Random(launch)
            )

            self.assertNotEqual(giver, receiver)
            if history:
                recent_givers = {
                    entry["giver"]
                    for entry in history
                    if launch - entry["launch"] <= ss.GIVER_COOLDOWN
                }
                recent_receivers = {
                    entry["receiver"]
                    for entry in history
                    if launch - entry["launch"] <= ss.RECEIVER_COOLDOWN
                }
                self.assertNotIn(giver, recent_givers)
                self.assertNotIn(receiver, recent_receivers)

            history.append(
                {"launch": launch, "giver": giver, "receiver": receiver}
            )

    def test_raises_when_every_giver_is_blocked(self) -> None:
        history = [
            {"launch": 1, "giver": "A", "receiver": "B"},
            {"launch": 2, "giver": "B", "receiver": "A"},
            {"launch": 3, "giver": "A", "receiver": "B"},
        ]

        with self.assertRaises(RuntimeError):
            ss.choose_pair(["A", "B"], history, random.Random(1))


class InventoryTests(unittest.TestCase):
    def test_load_inventory_reads_simple_yaml(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "inventory.yml"
            path.write_text(
                "# comment\nperson1: person1@example.com\n"
                "person2: person2@example.com\n",
                encoding="utf-8",
            )

            self.assertEqual(
                ss.load_inventory(path),
                {
                    "person1": "person1@example.com",
                    "person2": "person2@example.com",
                },
            )

    def test_missing_inventory_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "missing.yml"

            with self.assertRaises(RuntimeError):
                ss.load_inventory(path)

    def test_invalid_inventory_line_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "inventory.yml"
            path.write_text("not a valid entry\n", encoding="utf-8")

            with self.assertRaises(RuntimeError):
                ss.load_inventory(path)


class StateTests(unittest.TestCase):
    def test_missing_state_is_empty(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            self.assertEqual(ss.load_history(path), [])

    def test_state_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            history = [
                {
                    "launch": 1,
                    "giver": "A",
                    "receiver": "B",
                    "timestamp": "2026-12-01T09:00:00+00:00",
                }
            ]

            ss.save_history(history, path)

            self.assertEqual(ss.load_history(path), history)

    def test_invalid_json_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            path.write_text("{not json", encoding="utf-8")

            with self.assertRaises(RuntimeError):
                ss.load_history(path)

    def test_non_list_state_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            path.write_text(json.dumps({"history": []}), encoding="utf-8")

            with self.assertRaises(RuntimeError):
                ss.load_history(path)


class GotifyTests(unittest.TestCase):
    def test_load_env_reads_simple_values(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            path.write_text(
                "\n".join(
                    [
                        "# comment",
                        "GOTIFY_URL=https://gotify.example",
                        'GOTIFY_TOKEN="abc123"',
                        "export EXTRA=value",
                    ]
                ),
                encoding="utf-8",
            )

            self.assertEqual(
                ss.load_env(path),
                {
                    "GOTIFY_URL": "https://gotify.example",
                    "GOTIFY_TOKEN": "abc123",
                    "EXTRA": "value",
                },
            )

    def test_send_gotify_posts_the_message(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            env_path = Path(directory) / ".env"
            env_path.write_text(
                "GOTIFY_URL=https://gotify.example/\nGOTIFY_TOKEN=abc123\n",
                encoding="utf-8",
            )
            response = MagicMock()
            response.__enter__.return_value = response

            with (
                patch.object(ss, "ENV_FILE", env_path),
                patch.object(ss, "urlopen", return_value=response) as urlopen,
                patch.dict(os.environ, {"SECRET_SANTA_DISABLE_GOTIFY": "0"}),
            ):
                ss.send_gotify("Launch 1", "A -> B", priority=7)

            request = urlopen.call_args.args[0]
            self.assertEqual(
                request.full_url,
                "https://gotify.example/message",
            )
            self.assertEqual(
                request.get_header("X-gotify-key"), "abc123"
            )
            self.assertEqual(urlopen.call_args.kwargs["timeout"], 10)
            self.assertEqual(
                json.loads(request.data.decode("utf-8")),
                {
                    "title": "Launch 1",
                    "message": "A -> B",
                    "priority": 7,
                },
            )
            self.assertEqual(
                request.get_header("User-agent"), "SecretSanta/1.0"
            )

    def test_send_gotify_requires_configuration(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            env_path = Path(directory) / "missing.env"

            with (
                patch.object(ss, "ENV_FILE", env_path),
                patch.dict(os.environ, {"SECRET_SANTA_DISABLE_GOTIFY": "0"}),
            ):
                with self.assertRaises(RuntimeError):
                    ss.send_gotify("Title", "Message")

    def test_send_gotify_can_be_disabled(self) -> None:
        with (
            patch.object(ss, "urlopen") as urlopen,
            patch.dict(os.environ, {"SECRET_SANTA_DISABLE_GOTIFY": "1"}),
        ):
            ss.send_gotify("Title", "Message")

        urlopen.assert_not_called()


class EmailTests(unittest.TestCase):
    def test_load_mail_config(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            env_path = Path(directory) / ".env"
            env_path.write_text(
                "\n".join(
                    [
                        "SCW_MAIL_URL=smtp.example.com",
                        "SCW_MAIL_USER=user",
                        "SCW_MAIL_PASSWORD=secret",
                        "SCW_SOURCE_MAIL=\"Secret Santa de l'OLU\" "
                        "<sender@example.com>",
                        "DEV_EMAIL_DOMAIN=dev.example.com",
                    ]
                ),
                encoding="utf-8",
            )

            with patch.object(send_emails, "ENV_FILE", env_path):
                config = send_emails.load_mail_config()

            self.assertEqual(config["SCW_MAIL_HOST"], "smtp.example.com")
            self.assertEqual(config["SCW_MAIL_PORT"], "587")
            self.assertEqual(config["SCW_SOURCE_NAME"], "Secret Santa de l'OLU")
            self.assertEqual(config["SCW_SOURCE_EMAIL"], "sender@example.com")
            self.assertEqual(config["DEV_EMAIL_DOMAIN"], "dev.example.com")

    def test_load_mail_config_requires_settings(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            env_path = Path(directory) / ".env"
            env_path.write_text("SCW_MAIL_URL=smtp.example.com\n", encoding="utf-8")

            with patch.object(send_emails, "ENV_FILE", env_path):
                with self.assertRaises(RuntimeError):
                    send_emails.load_mail_config()

    def test_dev_and_prod_recipients(self) -> None:
        inventory = {
            "A": "a@example.com",
            "B": "b@example.com",
        }

        self.assertEqual(
            send_emails.email_recipients(inventory, "dev", "dev.example.com"),
            [
                ("A", "santa-a@dev.example.com"),
                ("B", "santa-b@dev.example.com"),
            ],
        )
        self.assertEqual(
            send_emails.email_recipients(inventory, "prod"),
            [
                ("A", "a@example.com"),
                ("B", "b@example.com"),
            ],
        )

    def test_dev_recipients_require_a_domain(self) -> None:
        with self.assertRaises(RuntimeError):
            send_emails.email_recipients({"A": "a@example.com"}, "dev")

    def test_invalid_prod_recipient_is_rejected(self) -> None:
        with self.assertRaises(RuntimeError):
            send_emails.email_recipients({"A": "not-an-email"}, "prod")

    def test_parse_mail_template_splits_sections(self) -> None:
        sections = send_emails.parse_mail_template(
            "=== subject ===\nSujet\n\n"
            "=== text ===\nTexte\n\n"
            "=== html ===\n<p>HTML</p>\n"
        )

        self.assertEqual(sections["subject"], "Sujet")
        self.assertEqual(sections["text"], "Texte")
        self.assertEqual(sections["html"], "<p>HTML</p>")

    def test_parse_mail_template_requires_all_sections(self) -> None:
        with self.assertRaises(RuntimeError):
            send_emails.parse_mail_template("=== subject ===\nSujet\n")

    def test_build_email_has_text_and_html_parts(self) -> None:
        config = {
            "SCW_SOURCE_EMAIL": "sender@example.com",
            "SCW_SOURCE_NAME": "Secret Santa de l'OLU",
        }
        message = send_emails.build_email(
            "A",
            "a@example.com",
            "A",
            "B",
            "décembre 2026",
            config,
            "=== subject ===\n"
            "Tirage du secret santa de {{ month }}\n\n"
            "=== text ===\n"
            "{{ giver }} doit offrir un cadeau à {{ receiver }}.\n\n"
            "=== html ===\n"
            "<html><body>{{ giver }} -> {{ receiver }} "
            "({{ month }})</body></html>",
        )

        self.assertTrue(message.is_multipart())
        self.assertEqual(
            message["Subject"], "Tirage du secret santa de décembre 2026"
        )
        self.assertEqual(
            message["From"],
            "Secret Santa de l'OLU <sender@example.com>",
        )
        self.assertEqual(message["To"], "A <a@example.com>")
        self.assertEqual(message["Auto-Submitted"], "auto-generated")
        self.assertEqual(message["Content-Language"], "fr")

        text_body = message.get_body(preferencelist=("plain",)).get_content()
        html_body = message.get_body(preferencelist=("html",)).get_content()
        self.assertIn("A doit offrir un cadeau à B.", text_body)
        self.assertIn("A -> B", html_body)
        self.assertIn("décembre 2026", html_body)

    def test_build_email_capitalizes_first_letters(self) -> None:
        config = {
            "SCW_SOURCE_EMAIL": "sender@example.com",
            "SCW_SOURCE_NAME": "Secret Santa de l'OLU",
        }
        message = send_emails.build_email(
            "matthieu",
            "matthieu@example.com",
            "matthieu",
            "chloe",
            "décembre 2026",
            config,
            "=== subject ===\n"
            "Tirage du secret santa de {{ month }}\n\n"
            "=== text ===\n"
            "{{ giver }} doit offrir un cadeau à {{ receiver }}.\n\n"
            "=== html ===\n"
            "<p>{{ giver }} doit offrir un cadeau à {{ receiver }}.</p>",
        )

        self.assertEqual(message["To"], "Matthieu <matthieu@example.com>")
        text_body = message.get_body(preferencelist=("plain",)).get_content()
        html_body = message.get_body(preferencelist=("html",)).get_content()
        self.assertIn("Matthieu doit offrir un cadeau à Chloe.", text_body)
        self.assertIn("Matthieu doit offrir un cadeau à Chloe.", html_body)

    def test_capitalize_first_only_changes_the_first_letter(self) -> None:
        self.assertEqual(send_emails.capitalize_first("élise"), "Élise")
        self.assertEqual(
            send_emails.capitalize_first("jean-pierre"), "Jean-pierre"
        )
        self.assertEqual(send_emails.capitalize_first(""), "")

    def test_send_email_messages_uses_smtp(self) -> None:
        config = {
            "SCW_MAIL_HOST": "smtp.example.com",
            "SCW_MAIL_PORT": "587",
            "SCW_MAIL_USER": "user",
            "SCW_MAIL_PASSWORD": "secret",
        }
        message = EmailMessage()
        message["From"] = "sender@example.com"
        message["To"] = "recipient@example.com"
        message["Subject"] = "Subject"
        message.set_content("Body")

        with patch.object(send_emails.smtplib, "SMTP") as smtp:
            server = smtp.return_value
            send_emails.send_email_messages([message], config)

        smtp.assert_called_once_with(
            "smtp.example.com", 587, timeout=send_emails.SMTP_TIMEOUT
        )
        server.ehlo.assert_called()
        server.starttls.assert_called_once()
        server.login.assert_called_once_with("user", "secret")
        server.send_message.assert_called_once_with(message)
        server.quit.assert_called_once()


class CliTests(unittest.TestCase):
    def make_inventory(self, directory: str) -> Path:
        path = Path(directory) / "inventory.yml"
        path.write_text(INVENTORY, encoding="utf-8")
        return path

    def test_successive_runs_advance_the_launch_and_save_state(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            inventory_path = self.make_inventory(directory)
            state_path = Path(directory) / "state.json"

            with (
                patch.object(ss, "INVENTORY_FILE", inventory_path),
                patch.object(ss, "STATE_FILE", state_path),
                patch.object(ss, "datetime", fake_clock(DECEMBER_MORNING)),
                patch.object(ss, "send_gotify") as send_gotify,
                patch.object(send_emails, "send_email_messages") as send_email_messages,
            ):
                first_stdout = StringIO()
                with redirect_stdout(first_stdout):
                    random.seed(42)
                    result = ss.main([])

                self.assertEqual(result, 0)
                self.assertIn("Launch 1:", first_stdout.getvalue())
                first_history = ss.load_history(state_path)
                self.assertEqual(len(first_history), 1)
                self.assertIn(
                    first_history[0]["timestamp"], first_stdout.getvalue()
                )

                second_stdout = StringIO()
                with redirect_stdout(second_stdout):
                    random.seed(43)
                    result = ss.main([])

            self.assertEqual(result, 0)
            self.assertIn("Launch 2:", second_stdout.getvalue())
            self.assertEqual(len(ss.load_history(state_path)), 2)
            self.assertEqual(send_gotify.call_count, 2)
            self.assertEqual(
                send_gotify.call_args_list[0].args[0],
                "Secret Santa - launch 1",
            )
            self.assertIn(
                "gives a gift to", send_gotify.call_args_list[0].args[1]
            )
            send_email_messages.assert_not_called()

    def test_dev_mode_sends_to_dev_addresses_and_saves_state(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            inventory_path = self.make_inventory(directory)
            state_path = Path(directory) / "state.json"
            messages = []
            stdout = StringIO()

            with (
                patch.object(ss, "INVENTORY_FILE", inventory_path),
                patch.object(ss, "STATE_FILE", state_path),
                patch.object(ss, "datetime", fake_clock(DECEMBER_MORNING)),
                patch.object(
                    send_emails,
                    "load_mail_config",
                    return_value={
                        "SCW_SOURCE_EMAIL": "sender@example.com",
                        "DEV_EMAIL_DOMAIN": "dev.example.com",
                    },
                ),
                patch.object(
                    send_emails,
                    "send_email_messages",
                    side_effect=lambda batch, _: messages.extend(batch),
                ),
                patch.object(ss, "send_gotify"),
                redirect_stdout(stdout),
            ):
                result = ss.main(["--dev"])

            self.assertEqual(result, 0)
            self.assertEqual(len(ss.load_history(state_path)), 1)
            self.assertIn("Dev launch 1:", stdout.getvalue())
            self.assertIn("Emails sent to 5 recipients (dev).", stdout.getvalue())
            self.assertEqual(len(messages), 5)
            addresses = [
                address
                for _, address in getaddresses(
                    [str(message["To"]) for message in messages]
                )
            ]
            self.assertEqual(
                addresses,
                [f"santa-{person.lower()}@dev.example.com" for person in PEOPLE],
            )

    def test_prod_mode_sends_to_inventory_and_saves_state(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            inventory_path = self.make_inventory(directory)
            state_path = Path(directory) / "state.json"
            messages = []
            stdout = StringIO()

            with (
                patch.object(ss, "INVENTORY_FILE", inventory_path),
                patch.object(ss, "STATE_FILE", state_path),
                patch.object(ss, "datetime", fake_clock(DECEMBER_MORNING)),
                patch.object(
                    send_emails,
                    "load_mail_config",
                    return_value={"SCW_SOURCE_EMAIL": "sender@example.com"},
                ),
                patch.object(
                    send_emails,
                    "send_email_messages",
                    side_effect=lambda batch, _: messages.extend(batch),
                ),
                patch.object(ss, "send_gotify"),
                redirect_stdout(stdout),
            ):
                result = ss.main(["--prod"])

            self.assertEqual(result, 0)
            self.assertIn("Launch 1:", stdout.getvalue())
            self.assertIn("Emails sent to 5 recipients (prod).", stdout.getvalue())
            self.assertEqual(len(ss.load_history(state_path)), 1)
            self.assertEqual(len(messages), 5)
            addresses = [
                address
                for _, address in getaddresses(
                    [str(message["To"]) for message in messages]
                )
            ]
            self.assertEqual(
                addresses,
                [f"{person.lower()}@example.com" for person in PEOPLE],
            )

    def test_email_failure_does_not_save_state(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            inventory_path = self.make_inventory(directory)
            state_path = Path(directory) / "state.json"
            stderr = StringIO()

            with (
                patch.object(ss, "INVENTORY_FILE", inventory_path),
                patch.object(ss, "STATE_FILE", state_path),
                patch.object(ss, "datetime", fake_clock(DECEMBER_MORNING)),
                patch.object(
                    send_emails,
                    "load_mail_config",
                    return_value={"SCW_SOURCE_EMAIL": "sender@example.com"},
                ),
                patch.object(
                    send_emails,
                    "send_email_messages",
                    side_effect=RuntimeError("SMTP is down"),
                ),
                patch.object(ss, "send_gotify") as send_gotify,
                redirect_stdout(StringIO()),
                redirect_stderr(stderr),
            ):
                result = ss.main(["--prod"])

            self.assertEqual(result, 1)
            self.assertFalse(state_path.exists())
            self.assertIn("SMTP is down", stderr.getvalue())
            self.assertEqual(
                send_gotify.call_args.args[0], "Secret Santa - failure"
            )

    def test_dev_and_prod_are_mutually_exclusive(self) -> None:
        with redirect_stderr(StringIO()):
            with self.assertRaises(SystemExit):
                ss.main(["--dev", "--prod"])

    def test_invalid_state_logs_the_failure(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            inventory_path = self.make_inventory(directory)
            state_path = Path(directory) / "state.json"
            state_path.write_text("{not json", encoding="utf-8")
            stderr = StringIO()

            with (
                patch.object(ss, "INVENTORY_FILE", inventory_path),
                patch.object(ss, "STATE_FILE", state_path),
                patch.object(ss, "datetime", fake_clock(DECEMBER_MORNING)),
                patch.object(ss, "send_gotify") as send_gotify,
                redirect_stderr(stderr),
            ):
                result = ss.main([])

            self.assertEqual(result, 1)
            self.assertIn("Error:", stderr.getvalue())
            send_gotify.assert_called_once()
            self.assertEqual(
                send_gotify.call_args.args[0], "Secret Santa - failure"
            )
            self.assertEqual(send_gotify.call_args.kwargs["priority"], 8)

    def test_successful_launch_with_failed_logging_returns_error(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            inventory_path = self.make_inventory(directory)
            state_path = Path(directory) / "state.json"
            stderr = StringIO()

            with (
                patch.object(ss, "INVENTORY_FILE", inventory_path),
                patch.object(ss, "STATE_FILE", state_path),
                patch.object(ss, "datetime", fake_clock(DECEMBER_MORNING)),
                patch.object(
                    ss,
                    "send_gotify",
                    side_effect=RuntimeError("Gotify is down"),
                ),
                redirect_stdout(StringIO()),
                redirect_stderr(stderr),
            ):
                result = ss.main([])

            self.assertEqual(result, 1)
            self.assertEqual(len(ss.load_history(state_path)), 1)
            self.assertIn("was saved", stderr.getvalue())

    def test_missing_inventory_logs_the_failure(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            inventory_path = Path(directory) / "missing.yml"
            state_path = Path(directory) / "state.json"
            stderr = StringIO()

            with (
                patch.object(ss, "INVENTORY_FILE", inventory_path),
                patch.object(ss, "STATE_FILE", state_path),
                patch.object(ss, "datetime", fake_clock(DECEMBER_MORNING)),
                patch.object(ss, "send_gotify") as send_gotify,
                redirect_stderr(stderr),
            ):
                result = ss.main([])

            self.assertEqual(result, 1)
            self.assertEqual(len(ss.load_history(state_path)), 0)
            self.assertIn("inventory file not found", stderr.getvalue())
            send_gotify.assert_called_once()


class BirthdayMonthTests(unittest.TestCase):
    """January, July, August and October are skipped entirely."""

    def test_birthday_months_skip_the_launch(self) -> None:
        for month, name in (
            (1, "January"),
            (7, "July"),
            (8, "August"),
            (10, "October"),
        ):
            with self.subTest(month=month):
                with tempfile.TemporaryDirectory() as directory:
                    state_path = Path(directory) / "state.json"
                    stdout = StringIO()

                    with (
                        patch.object(
                            ss,
                            "datetime",
                            fake_clock(datetime(2027, month, 1, 10, 0, 0)),
                        ),
                        # The inventory is missing on purpose: the skip
                        # must happen before anything is read or sent.
                        patch.object(
                            ss,
                            "INVENTORY_FILE",
                            Path(directory) / "missing.yml",
                        ),
                        patch.object(ss, "STATE_FILE", state_path),
                        patch.object(ss, "send_gotify") as send_gotify,
                        patch.object(
                            send_emails, "send_email_messages"
                        ) as send_email_messages,
                        redirect_stdout(stdout),
                    ):
                        result = ss.main(["--prod"])

                    self.assertEqual(result, 0)
                    self.assertFalse(state_path.exists())
                    self.assertIn(name, stdout.getvalue())
                    self.assertIn("skipped", stdout.getvalue())
                    send_email_messages.assert_not_called()
                    send_gotify.assert_called_once()
                    self.assertEqual(
                        send_gotify.call_args.args[0],
                        "Secret Santa - skipped month",
                    )
                    self.assertIn("skipped", send_gotify.call_args.args[1])
                    self.assertIn(name, send_gotify.call_args.args[1])

    def test_failed_skip_notification_returns_error(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "state.json"
            stderr = StringIO()

            with (
                patch.object(ss, "datetime", fake_clock(JANUARY_MORNING)),
                patch.object(
                    ss,
                    "INVENTORY_FILE",
                    Path(directory) / "missing.yml",
                ),
                patch.object(ss, "STATE_FILE", state_path),
                patch.object(
                    ss,
                    "send_gotify",
                    side_effect=RuntimeError("Gotify is down"),
                ),
                redirect_stdout(StringIO()),
                redirect_stderr(stderr),
            ):
                result = ss.main(["--prod"])

            self.assertEqual(result, 1)
            self.assertFalse(state_path.exists())
            self.assertIn("Gotify logging failed", stderr.getvalue())
            self.assertIn("Gotify is down", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()

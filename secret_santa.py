#!/usr/bin/env python3
"""Pick one Secret Santa giver/receiver pair per launch.

Rules:
- A giver must sit out the next 2 launches.
- A receiver must sit out the next 2 launches.
- Nobody can give a gift to themselves.
- January, July, August and October are birthday months: the script
  exits right away without drawing anything.

The launch history is kept in a small local JSON file.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import send_emails
from env import ENV_FILE, load_env

GIVER_COOLDOWN = 2
RECEIVER_COOLDOWN = 2
# January, July, August and October are birthday months: the draw is
# skipped so nobody gets a Secret Santa gift on top of their birthday gift.
BIRTHDAY_MONTHS = frozenset({1, 7, 8, 10})
STATE_FILE = Path(__file__).resolve().with_name("state.json")
INVENTORY_FILE = Path(__file__).resolve().with_name("inventory.yml")


def load_inventory(path: Path = INVENTORY_FILE) -> dict[str, str]:
    """Read the local firstname: email inventory."""
    if not path.exists():
        raise RuntimeError(f"inventory file not found: {path}")

    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise RuntimeError(f"cannot read {path}: {exc}") from exc

    inventory = {}
    for line_number, raw_line in enumerate(lines, start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue

        name, separator, email = line.partition(":")
        name = name.strip().strip("'\"")
        email = email.strip().strip("'\"")
        if not separator or not name or not email:
            raise RuntimeError(
                f"{path}:{line_number}: expected 'firstname: email'"
            )

        inventory[name] = email

    if not inventory:
        raise RuntimeError(f"{path} is empty")
    return inventory


def send_gotify(title: str, message: str, priority: int = 5) -> None:
    """Send a notification through the Gotify app token in .env."""
    if os.environ.get("SECRET_SANTA_DISABLE_GOTIFY") == "1":
        return

    config = load_env(ENV_FILE)
    base_url = config.get("GOTIFY_URL", "").strip()
    token = config.get("GOTIFY_TOKEN", "").strip()
    if not base_url or not token:
        raise RuntimeError("GOTIFY_URL and GOTIFY_TOKEN must be set in .env")

    payload = json.dumps(
        {"title": title, "message": message, "priority": priority}
    ).encode("utf-8")
    request = Request(
        f"{base_url.rstrip('/')}/message",
        data=payload,
        headers={
            "Content-Type": "application/json",
            "X-Gotify-Key": token,
            "User-Agent": "SecretSanta/1.0",
        },
        method="POST",
    )

    try:
        with urlopen(request, timeout=10) as response:
            response.read()
    except HTTPError as exc:
        raise RuntimeError(f"Gotify returned HTTP {exc.code} {exc.reason}") from exc
    except URLError as exc:
        raise RuntimeError(f"could not reach Gotify: {exc.reason}") from exc
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"could not send Gotify message: {exc}") from exc


def load_history(path: Path = STATE_FILE) -> list[dict]:
    if not path.exists():
        return []
    try:
        history = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"cannot read {path}: {exc}") from exc
    if not isinstance(history, list):
        raise RuntimeError(f"{path} must contain a JSON list")
    return history


def save_history(history: list[dict], path: Path = STATE_FILE) -> None:
    try:
        path.write_text(json.dumps(history, indent=2) + "\n", encoding="utf-8")
    except OSError as exc:
        raise RuntimeError(f"cannot write {path}: {exc}") from exc


def blocked_people(history: list[dict], launch: int, role: str, cooldown: int) -> set[str]:
    return {
        entry[role]
        for entry in history
        if 0 < launch - entry["launch"] <= cooldown
    }


def choose_pair(
    people: list[str], history: list[dict], rng=random
) -> tuple[int, str, str]:
    """Choose uniformly from every pair allowed by the cooldown rules."""
    launch = len(history) + 1

    blocked_givers = {
        name.lower()
        for name in blocked_people(history, launch, "giver", GIVER_COOLDOWN)
    }
    blocked_receivers = {
        name.lower()
        for name in blocked_people(
            history, launch, "receiver", RECEIVER_COOLDOWN
        )
    }

    pairs = [
        (giver, receiver)
        for giver in people
        for receiver in people
        if giver.lower() != receiver.lower()
        and giver.lower() not in blocked_givers
        and receiver.lower() not in blocked_receivers
    ]

    if not pairs:
        raise RuntimeError("no valid giver/receiver pair is available")

    giver, receiver = rng.choice(pairs)
    return launch, giver, receiver


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Pick one Secret Santa giver and receiver for this launch."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--dev",
        action="store_true",
        help=(
            "send test emails to santa-<firstname>@<DEV_EMAIL_DOMAIN> "
            "from .env and save state"
        ),
    )
    mode.add_argument(
        "--prod",
        action="store_true",
        help="send emails to inventory addresses and save state",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    mode = "dev" if args.dev else "prod" if args.prod else None

    now = datetime.now()
    if now.month in BIRTHDAY_MONTHS:
        month = now.strftime("%B")
        print(f"{month} is a birthday month: launch skipped.")
        try:
            send_gotify(
                "Secret Santa - skipped month",
                f"Hey, this month is skipped: {month} is a birthday "
                "month, no Secret Santa draw to avoid double gifts.",
            )
        except Exception as exc:
            print(f"Gotify logging failed: {exc}", file=sys.stderr)
            return 1
        return 0

    try:
        inventory = load_inventory(INVENTORY_FILE)
        people = list(inventory)
        history = load_history(STATE_FILE)
        launch, giver, receiver = choose_pair(people, history)
        timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds")

        recipient_count = 0
        if mode is not None:
            recipient_count = send_emails.send_launch_emails(
                inventory, mode, giver, receiver
            )

        history.append(
            {
                "launch": launch,
                "giver": giver,
                "receiver": receiver,
                "timestamp": timestamp,
            }
        )
        save_history(history, STATE_FILE)
    except Exception as exc:
        error_message = f"{type(exc).__name__}: {exc}"
        print(f"Error: {error_message}", file=sys.stderr)
        try:
            send_gotify("Secret Santa - failure", error_message, priority=8)
        except Exception as notify_exc:
            print(f"Gotify logging failed: {notify_exc}", file=sys.stderr)
        return 1

    label = "Dev launch" if mode == "dev" else "Launch"
    print(f"{label} {launch}: {giver} -> {receiver} ({timestamp})")
    if mode is not None:
        print(f"Emails sent to {recipient_count} recipients ({mode}).")

    notification = f"{giver} gives a gift to {receiver}."
    if mode == "dev":
        notification += " (dev emails sent)"
    elif mode == "prod":
        notification += " (emails sent)"

    try:
        send_gotify(f"Secret Santa - launch {launch}", notification)
    except Exception as exc:
        print(
            f"{label} {launch} was saved, but Gotify logging failed: {exc}",
            file=sys.stderr,
        )
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

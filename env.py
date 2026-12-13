"""Read simple KEY=VALUE settings from the local .env file."""

from __future__ import annotations

from pathlib import Path

ENV_FILE = Path(__file__).resolve().with_name(".env")


def load_env(path: Path = ENV_FILE) -> dict[str, str]:
    """Read simple KEY=VALUE lines from .env."""
    if not path.exists():
        return {}

    values = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()

        key, separator, value = line.partition("=")
        if not separator:
            continue

        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]

        values[key.strip()] = value

    return values

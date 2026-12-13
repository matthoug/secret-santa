#!/usr/bin/env bash
#
# Run the Secret Santa picker many times against a temporary state file,
# then report how many different givers and receivers were selected.

set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PYTHON="${PYTHON:-python3}"
RUNS="${1:-1000}"

if ! [[ "$RUNS" =~ ^[1-9][0-9]*$ ]]; then
    echo "Usage: $0 [number-of-runs]" >&2
    exit 1
fi

TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

# Run from a copy so the real state.json is not modified.
cp "$SCRIPT_DIR/secret_santa.py" "$SCRIPT_DIR/send_emails.py" \
    "$SCRIPT_DIR/env.py" "$TMP_DIR/"
if [[ -f "$SCRIPT_DIR/inventory.yml" ]]; then
    cp "$SCRIPT_DIR/inventory.yml" "$TMP_DIR/inventory.yml"
else
    cp "$SCRIPT_DIR/inventory.example.yml" "$TMP_DIR/inventory.yml"
fi

for ((run = 1; run <= RUNS; run++)); do
    SECRET_SANTA_DISABLE_GOTIFY=1 "$PYTHON" "$TMP_DIR/secret_santa.py" >/dev/null
done

STATE_FILE="$TMP_DIR/state.json"

GIVERS="$(grep -o '"giver": "[^"]*"' "$STATE_FILE" | cut -d'"' -f4)"
RECEIVERS="$(grep -o '"receiver": "[^"]*"' "$STATE_FILE" | cut -d'"' -f4)"

echo "Runs: $RUNS"
echo "Unique givers: $(printf '%s\n' "$GIVERS" | sort -u | wc -l)"
echo "Unique receivers: $(printf '%s\n' "$RECEIVERS" | sort -u | wc -l)"
echo
echo "Giver counts:"
printf '%s\n' "$GIVERS" | sort | uniq -c | sort -rn
echo
echo "Receiver counts:"
printf '%s\n' "$RECEIVERS" | sort | uniq -c | sort -rn

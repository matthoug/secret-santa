# Secret Santa

A small Python script that picks one giver/receiver pair per launch, remembers
past launches in a local `state.json` file, and can email the result to all
participants. No database is needed.

Names and email addresses are loaded from a local `inventory.yml` file.

## Files

- `secret_santa.py` — selection rules, cooldowns, `state.json`, Gotify logging,
  and the `--dev` / `--prod` command line.
- `send_emails.py` — all email logic: template rendering, recipient addresses,
  message headers, and SMTP sending.
- `env.py` — shared `.env` reader used by both scripts.
- `mail.j2` — all French email content: subject, plain-text body, and HTML body.
- `inventory.yml` — real names and addresses (gitignored).

## Rules

- The giver and receiver are always two different people.
- A giver sits out the next **2 launches** before giving again.
  Example: someone who gives at launch 1 can give again at launch 4.
- A receiver sits out the next **2 launches** before receiving again.
  Example: someone who receives at launch 1 can receive again at launch 4.
- Each launch picks at random from all pairs allowed by those rules.
- **January, July, August and October have no launch at all.** Those are
  birthday months, so the draw is skipped to avoid a gift on top of the
  birthday gift. The script exits right away and sends a single
  "this month is skipped" Gotify notification.

Cooldowns are based on launches, not calendar dates.

## Inventory

Copy the anonymized example and fill in the real entries:

```bash
cp inventory.example.yml inventory.yml
```

Format:

```yaml
firstname: firstname@example.com
```

The script reads `inventory.yml` directly from its own directory. The real
inventory is ignored by git because it contains personal email addresses;
`inventory.example.yml` is the safe, anonymized file that can be committed.

## Usage

Pick a pair without sending email:

```bash
python3 secret_santa.py
```

This still saves the launch to `state.json`.

Send a test email to every participant, redirected to your own domain:

```bash
python3 secret_santa.py --dev
```

`--dev` sends to `santa-<firstname>@<DEV_EMAIL_DOMAIN>` instead of the
inventory addresses. `DEV_EMAIL_DOMAIN` is configured in `.env` (for example
`dev.example.com`). Apart from the recipient, it behaves exactly like
`--prod`: the launch is saved to `state.json`, so testing **does consume a
launch**.

Send the real emails and save the launch:

```bash
python3 secret_santa.py --prod
```

`--prod` sends to the addresses in `inventory.yml`.

## Email configuration

Scaleway Transactional Email settings are read from `.env`:

```dotenv
SCW_MAIL_URL=smtp.tem.scaleway.com
SCW_MAIL_USER=your-smtp-user
SCW_MAIL_PASSWORD=your-smtp-password

# Optional, defaults to 587 (STARTTLS). Use 465 for implicit TLS.
SCW_MAIL_PORT=587
SCW_SOURCE_MAIL="Secret Santa de l'OLU" <sender@example.com>

# Domain used by --dev: santa-<firstname>@<DEV_EMAIL_DOMAIN>
DEV_EMAIL_DOMAIN=dev.example.com
```

The email code lives in `send_emails.py`; `secret_santa.py` only calls it once
a pair has been selected. The source domain must be verified in Scaleway and
have valid SPF, DKIM, and DMARC records. The message is sent as multipart plain
text + HTML, with no images, no tracking pixels, and a French subject/body.

## Email template

All email text lives in `mail.j2`, split into three sections:

```text
=== subject ===
Tirage du secret santa de {{ month }}

=== text ===
...plain-text version...

=== html ===
...HTML version...
```

Both a plain-text and an HTML version are sent because that is the standard
multipart email format that keeps messages out of spam filters. The available
placeholders are `{{ month }}`, `{{ giver }}`, and `{{ receiver }}`. Values are
HTML-escaped in the HTML section only. First names are capitalized in the email
body and in the `To` header. The `From` display name comes from
`SCW_SOURCE_MAIL` in `.env`.

## Gotify logging

The script sends a Gotify notification after every successful launch and when it
fails. Put the settings in `.env` next to the script:

```dotenv
GOTIFY_URL=https://notify.example.com
GOTIFY_TOKEN=your-app-token
```

To disable Gotify for a manual run:

```bash
SECRET_SANTA_DISABLE_GOTIFY=1 python3 secret_santa.py
```

If the log message cannot be sent, the error is printed to stderr. A launch that
was already saved stays saved.

## Monthly cron

Run at 10:00 on the first day of every month:

```cron
0 10 1 * * /usr/bin/python3 /path/to/secret_santa/secret_santa.py --prod >> /path/to/secret_santa/secret_santa.log 2>&1
```

Adjust the Python path if needed (`which python3`). The log file lives in the
repository directory and is gitignored.

In January, July, August and October the script still exits `0`, so a
health-check ping chained after the job with `&&` keeps working.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

The tests mock email sending. They never contact the SMTP server.

## Randomness test

Run 100 launches against a temporary state file and count unique givers and
receivers:

```bash
./test_randomness.sh
```

The real `state.json` is left untouched. You can pass a different run count:

```bash
./test_randomness.sh 500
```

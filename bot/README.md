# El Cargo Telegram bot

Reads its settings from the shared `.env` in the project root (see `../.env.example`).
Images and instruction videos live in `media/`.

## How it talks to Django

The bot loads the Django project (`core.settings`) and uses its models directly through the ORM —
no HTTP API in between:

- registration creates the `Client` with `cargo.serializers.ClientSerializer` (same validation as the API);
- WhatsApp login codes use `cargo.otp.send_otp` / `verify_otp`.

The databases stay separate:

- `bot/users.db` — the bot's own SQLite file (Telegram users, login state);
- `../db.sqlite3` — Django's database; the bot only touches Django's tables in it through the ORM.

So the bot must run on the same server as Django, with read/write access to `../db.sqlite3`,
and Django migrations must be applied before the bot starts.

## Run

```bash
python -m venv .venv
.venv/bin/pip install -r requirements.txt
cd .. && bot/.venv/bin/python manage.py migrate && cd bot
.venv/bin/python appp.py
```

On the server it runs as the `el-cargo-bot` systemd service (`el-cargo-bot.service`).
Logs: `journalctl -u el-cargo-bot -f` or `logs/bot.log`.

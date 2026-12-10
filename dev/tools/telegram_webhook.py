"""Points the Telegram bot at the deployed app: setWebhook to PUBLIC_URL/tg/<TELEGRAM_WEBHOOK_SECRET>.
Usage: TELEGRAM_TOKEN=... PUBLIC_URL=https://... TELEGRAM_WEBHOOK_SECRET=... .venv/bin/python dev/tools/telegram_webhook.py
Run it once after the first deploy, and again if the address or the secret changes. Prints Telegram's answer."""
import os

import httpx

token, url, secret = (os.environ[k] for k in ("TELEGRAM_TOKEN", "PUBLIC_URL", "TELEGRAM_WEBHOOK_SECRET"))
answer = httpx.post(f"https://api.telegram.org/bot{token}/setWebhook",
                    json={"url": f"{url.rstrip('/')}/tg/{secret}", "secret_token": secret, "allowed_updates": ["message", "callback_query"]})
print(answer.status_code, answer.json().get("description", answer.text[:200]))

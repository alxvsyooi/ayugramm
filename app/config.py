import os
from pathlib import Path

DATA_DIR = Path(os.environ.get("DATA_DIR", "./data")).resolve()
DATA_DIR.mkdir(parents=True, exist_ok=True)

API_ID = int(os.environ.get("TG_API_ID", "0") or 0)
API_HASH = os.environ.get("TG_API_HASH", "")
APP_PASSWORD = os.environ.get("APP_PASSWORD", "")
PORT = int(os.environ.get("PORT", "8080"))

# Apple requires the VAPID "sub" claim to be a mailto: or https: URL.
# Railway sets RAILWAY_PUBLIC_DOMAIN for services with a public domain.
_public_domain = os.environ.get("RAILWAY_PUBLIC_DOMAIN", "")
VAPID_SUBJECT = os.environ.get(
    "VAPID_SUBJECT",
    f"https://{_public_domain}" if _public_domain else "mailto:noreply@example.com",
)

SESSION_PATH = DATA_DIR / "telegram"  # Telethon appends .session
VAPID_KEY_PATH = DATA_DIR / "vapid_private.pem"
SECRET_PATH = DATA_DIR / "cookie_secret"
SUBSCRIPTIONS_PATH = DATA_DIR / "subscriptions.json"

RECENT_LIMIT = 100

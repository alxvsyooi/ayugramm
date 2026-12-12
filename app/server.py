import asyncio
import hashlib
import hmac
import logging
import secrets
from pathlib import Path

from aiohttp import web
from telethon.errors import FloodWaitError, PhoneNumberInvalidError, RPCError

from . import config
from .push import PushService
from .telegram import TelegramWatcher

log = logging.getLogger("server")

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
COOKIE = "tgpush_auth"


def _cookie_secret() -> bytes:
    if config.SECRET_PATH.exists():
        return config.SECRET_PATH.read_bytes()
    secret = secrets.token_bytes(32)
    config.SECRET_PATH.write_bytes(secret)
    return secret


SECRET = _cookie_secret()
# Changing APP_PASSWORD invalidates every existing login cookie.
AUTH_TOKEN = hmac.new(SECRET, config.APP_PASSWORD.encode(), hashlib.sha256).hexdigest()


def is_authed(request: web.Request) -> bool:
    return hmac.compare_digest(request.cookies.get(COOKIE, ""), AUTH_TOKEN)


@web.middleware
async def auth_middleware(request: web.Request, handler):
    path = request.path
    public = path in ("/api/login", "/manifest.webmanifest", "/sw.js", "/health") or path.startswith("/static/")
    if path.startswith("/api/") and not public and not is_authed(request):
        return web.json_response({"error": "unauthorized"}, status=401)
    return await handler(request)


def error(message: str, status: int = 400) -> web.Response:
    return web.json_response({"error": message}, status=status)


async def index(request: web.Request) -> web.Response:
    page = "index.html" if is_authed(request) else "login.html"
    return web.FileResponse(STATIC_DIR / page, headers={"Cache-Control": "no-store"})


async def login(request: web.Request) -> web.Response:
    data = await request.json()
    password = str(data.get("password", ""))
    if not config.APP_PASSWORD or not hmac.compare_digest(password, config.APP_PASSWORD):
        await asyncio.sleep(1)
        return error("Неверный пароль", 403)
    response = web.json_response({"ok": True})
    response.set_cookie(COOKIE, AUTH_TOKEN, max_age=365 * 24 * 3600, httponly=True, secure=True, samesite="Lax")
    return response


async def status(request: web.Request) -> web.Response:
    watcher: TelegramWatcher = request.app["watcher"]
    push: PushService = request.app["push"]
    return web.json_response(
        {
            "telegram": watcher.state,
            "me": watcher.me_name,
            "vapidPublicKey": push.public_key,
            "subscriptions": push.count,
        }
    )


async def tg_phone(request: web.Request) -> web.Response:
    data = await request.json()
    phone = str(data.get("phone", "")).strip()
    if not phone:
        return error("Укажи номер телефона")
    try:
        await request.app["watcher"].send_code(phone)
    except PhoneNumberInvalidError:
        return error("Неверный номер телефона")
    except FloodWaitError as exc:
        return error(f"Telegram просит подождать {exc.seconds} с")
    except RPCError as exc:
        return error(f"Ошибка Telegram: {exc}")
    return web.json_response({"ok": True})


async def tg_code(request: web.Request) -> web.Response:
    data = await request.json()
    try:
        result = await request.app["watcher"].sign_in_code(str(data.get("code", "")).strip())
    except ValueError as exc:
        return error(str(exc))
    except RPCError as exc:
        return error(f"Ошибка Telegram: {exc}")
    return web.json_response({"state": result})


async def tg_password(request: web.Request) -> web.Response:
    data = await request.json()
    try:
        await request.app["watcher"].sign_in_password(str(data.get("password", "")))
    except ValueError as exc:
        return error(str(exc))
    except RPCError as exc:
        return error(f"Ошибка Telegram: {exc}")
    return web.json_response({"state": "ready"})


async def tg_logout(request: web.Request) -> web.Response:
    await request.app["watcher"].logout()
    return web.json_response({"ok": True})


async def push_subscribe(request: web.Request) -> web.Response:
    data = await request.json()
    subscription = data.get("subscription") or {}
    if not subscription.get("endpoint") or not subscription.get("keys"):
        return error("Некорректная подписка")
    request.app["push"].add(subscription)
    return web.json_response({"ok": True})


async def push_test(request: web.Request) -> web.Response:
    await request.app["push"].send({"title": "Проверка", "body": "Уведомления работают", "tag": "test"})
    return web.json_response({"ok": True})


async def messages(request: web.Request) -> web.Response:
    return web.json_response({"messages": list(request.app["watcher"].recent)})


async def health(request: web.Request) -> web.Response:
    return web.json_response({"ok": True})


async def open_chat(request: web.Request) -> web.Response:
    return web.FileResponse(STATIC_DIR / "open.html", headers={"Cache-Control": "no-cache"})


async def static_root_file(request: web.Request) -> web.Response:
    # The service worker must be served from the root to control the whole app.
    name = request.match_info["name"]
    return web.FileResponse(STATIC_DIR / name, headers={"Cache-Control": "no-cache"})


async def on_startup(app: web.Application) -> None:
    # Connect in the background so the site is reachable even while
    # Telegram is not (and the health check passes).
    app["watcher_task"] = asyncio.create_task(app["watcher"].start())


async def on_cleanup(app: web.Application) -> None:
    app["watcher_task"].cancel()
    await app["watcher"].stop()


def create_app() -> web.Application:
    app = web.Application(middlewares=[auth_middleware])
    push = PushService()
    app["push"] = push
    app["watcher"] = TelegramWatcher(push)
    app.router.add_get("/", index)
    app.router.add_get("/health", health)
    app.router.add_get("/open", open_chat)
    app.router.add_get("/{name:(sw\\.js|manifest\\.webmanifest)}", static_root_file)
    app.router.add_post("/api/login", login)
    app.router.add_get("/api/status", status)
    app.router.add_post("/api/tg/phone", tg_phone)
    app.router.add_post("/api/tg/code", tg_code)
    app.router.add_post("/api/tg/password", tg_password)
    app.router.add_post("/api/tg/logout", tg_logout)
    app.router.add_post("/api/push/subscribe", push_subscribe)
    app.router.add_post("/api/push/test", push_test)
    app.router.add_get("/api/messages", messages)
    app.router.add_static("/static/", STATIC_DIR)
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    return app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    if not config.API_ID or not config.API_HASH:
        raise SystemExit("TG_API_ID and TG_API_HASH must be set")
    if not config.APP_PASSWORD:
        raise SystemExit("APP_PASSWORD must be set")
    web.run_app(create_app(), port=config.PORT)


if __name__ == "__main__":
    main()

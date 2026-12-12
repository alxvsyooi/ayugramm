import asyncio
import logging
import time
from datetime import datetime, timezone
from collections import deque

from telethon import TelegramClient, events
from telethon.errors import (
    PasswordHashInvalidError,
    PhoneCodeExpiredError,
    PhoneCodeInvalidError,
    SessionPasswordNeededError,
)
from telethon.tl.functions.account import GetNotifySettingsRequest
from telethon.tl.functions.users import GetUsersRequest
from telethon.tl.types import (
    InputNotifyPeer,
    InputNotifyUsers,
    InputUserSelf,
    UpdateNotifySettings,
    User,
    UserStatusOnline,
)

from . import config
from .push import PushService

log = logging.getLogger("telegram")


def describe_media(message) -> str:
    if message.photo:
        return "📷 Фото"
    if message.voice:
        return "🎤 Голосовое"
    if message.video_note:
        return "⏺ Кружок"
    if message.video:
        return "🎬 Видео"
    if message.sticker:
        return "Стикер"
    if message.gif:
        return "GIF"
    if message.document:
        return "📎 Файл"
    if message.geo:
        return "📍 Геопозиция"
    if message.contact:
        return "👤 Контакт"
    if message.poll:
        return "📊 Опрос"
    return "Сообщение"


def display_name(user) -> str:
    if user is None:
        return "Неизвестный"
    name = " ".join(part for part in (getattr(user, "first_name", None), getattr(user, "last_name", None)) if part)
    return name or getattr(user, "username", None) or str(user.id)


def chat_url(user) -> str:
    """tg:// link that AyuGram (Telegram 12.9.2) opens for this sender.

    resolve?domain / resolve?phone open the chat itself; without a username
    or visible phone, user?id opens the profile ("Message" is one tap away).
    """
    username = getattr(user, "username", None)
    if not username:
        for u in getattr(user, "usernames", None) or []:
            if getattr(u, "active", False):
                username = u.username
                break
    if username:
        return f"tg://resolve?domain={username}"
    phone = getattr(user, "phone", None)
    if phone:
        return f"tg://resolve?phone={phone}"
    return f"tg://user?id={user.id}"


class TelegramWatcher:
    """Receives private messages and forwards them as web push.

    Only reads incoming updates: it never marks messages as read and never
    sends an online status, so the account stays invisible as before.
    """

    def __init__(self, push: PushService) -> None:
        self.push = push
        self.client = TelegramClient(str(config.SESSION_PATH), config.API_ID, config.API_HASH)
        self.recent: deque[dict] = deque(maxlen=config.RECENT_LIMIT)
        self.me_name: str | None = None
        self.connected = False
        self._phone: str | None = None
        self._phone_code_hash: str | None = None
        # peer id -> (checked at, muted); cleared when notify settings change.
        self._mute_cache: dict[int, tuple[float, bool]] = {}
        self.client.add_event_handler(self._on_message, events.NewMessage(incoming=True))
        self.client.add_event_handler(self._on_raw_update, events.Raw(UpdateNotifySettings))

    async def _on_raw_update(self, update) -> None:
        self._mute_cache.clear()

    async def _am_online(self) -> bool:
        """Whether my account is online right now, i.e. AyuGram is open."""
        try:
            users = await self.client(GetUsersRequest([InputUserSelf()]))
            status = users[0].status if users else None
        except Exception:
            log.exception("Could not read my own status")
            return False
        online = isinstance(status, UserStatusOnline) and status.expires > datetime.now(timezone.utc)
        log.info("own status %s -> online=%s", type(status).__name__, online)
        return online

    async def _is_muted(self, event) -> bool:
        """Whether the chat is muted in Telegram (its own or the default setting)."""
        cached = self._mute_cache.get(event.chat_id)
        if cached and time.monotonic() - cached[0] < 300:
            return cached[1]
        muted = False
        try:
            peer = await event.get_input_chat()
            settings = await self.client(GetNotifySettingsRequest(InputNotifyPeer(peer)))
            mute_until = settings.mute_until
            if mute_until is None:
                defaults = await self.client(GetNotifySettingsRequest(InputNotifyUsers()))
                mute_until = defaults.mute_until
            muted = mute_until is not None and mute_until > datetime.now(timezone.utc)
        except Exception:
            log.exception("Could not read notify settings for %s", event.chat_id)
        self._mute_cache[event.chat_id] = (time.monotonic(), muted)
        return muted

    async def start(self) -> None:
        while True:
            try:
                await self.client.connect()
                if await self.client.is_user_authorized():
                    await self._on_authorized()
                self.connected = True
                return
            except (OSError, ConnectionError):
                log.exception("cannot reach Telegram, retrying in 30 s")
                await asyncio.sleep(30)

    async def stop(self) -> None:
        await self.client.disconnect()

    async def _on_authorized(self) -> None:
        me = await self.client.get_me()
        self.me_name = display_name(me)
        # Fetch dialogs once so Telethon knows the peers it gets updates for.
        await self.client.get_dialogs(limit=50)
        log.info("authorized as %s", self.me_name)

    @property
    def state(self) -> str:
        if not self.connected:
            return "connecting"
        if self.me_name:
            return "ready"
        if self._phone_code_hash:
            return "code_sent"
        return "need_login"

    async def send_code(self, phone: str) -> None:
        sent = await self.client.send_code_request(phone)
        self._phone = phone
        self._phone_code_hash = sent.phone_code_hash

    async def sign_in_code(self, code: str) -> str:
        """Returns "ready", "need_password" or raises ValueError with a message."""
        if not self._phone or not self._phone_code_hash:
            raise ValueError("Сначала отправь номер телефона")
        try:
            await self.client.sign_in(self._phone, code, phone_code_hash=self._phone_code_hash)
        except SessionPasswordNeededError:
            return "need_password"
        except PhoneCodeInvalidError:
            raise ValueError("Неверный код")
        except PhoneCodeExpiredError:
            self._phone_code_hash = None
            raise ValueError("Код истёк, отправь номер ещё раз")
        await self._finish_login()
        return "ready"

    async def sign_in_password(self, password: str) -> None:
        try:
            await self.client.sign_in(password=password)
        except PasswordHashInvalidError:
            raise ValueError("Неверный пароль 2FA")
        await self._finish_login()

    async def _finish_login(self) -> None:
        self._phone = None
        self._phone_code_hash = None
        await self._on_authorized()

    async def logout(self) -> None:
        await self.client.log_out()
        self.me_name = None
        self.recent.clear()
        # log_out() closes the connection; reconnect so a new login is possible.
        await self.client.connect()

    async def _on_message(self, event) -> None:
        if not event.is_private:
            return
        message = event.message
        sender = await event.get_sender()
        if isinstance(sender, User) and (sender.is_self or sender.bot):
            return

        name = display_name(sender)
        text = message.message or ""
        body = text if text else describe_media(message)
        if text and message.media:
            body = f"{describe_media(message)}: {text}"

        item = {
            "chat_id": event.chat_id,
            "name": name,
            "text": body,
            "date": int(message.date.timestamp()) if message.date else int(time.time()),
        }
        self.recent.appendleft(item)

        if await self._is_muted(event):
            return
        # AyuGram shows the message itself while it's open.
        if await self._am_online():
            return

        await self.push.send(
            {
                "title": name,
                "body": body[:300],
                "tag": f"chat-{event.chat_id}",
                "url": chat_url(sender) if isinstance(sender, User) else "tg://",
            }
        )

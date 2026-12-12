import asyncio
import base64
import json
import logging
import threading

from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from py_vapid import Vapid02
from pywebpush import WebPushException, webpush

from . import config

log = logging.getLogger("push")


def _load_vapid() -> Vapid02:
    if config.VAPID_KEY_PATH.exists():
        return Vapid02.from_file(str(config.VAPID_KEY_PATH))
    vapid = Vapid02()
    vapid.generate_keys()
    vapid.save_key(str(config.VAPID_KEY_PATH))
    log.info("generated new VAPID key pair")
    return vapid


class PushService:
    def __init__(self) -> None:
        self._vapid = _load_vapid()
        raw = self._vapid.public_key.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
        self.public_key = base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
        self._lock = threading.Lock()
        self._subscriptions = self._load_subscriptions()

    def _load_subscriptions(self) -> list[dict]:
        if not config.SUBSCRIPTIONS_PATH.exists():
            return []
        try:
            return json.loads(config.SUBSCRIPTIONS_PATH.read_text())
        except (OSError, ValueError):
            log.exception("subscriptions file unreadable, starting empty")
            return []

    def _save(self) -> None:
        tmp = config.SUBSCRIPTIONS_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._subscriptions))
        tmp.replace(config.SUBSCRIPTIONS_PATH)

    @property
    def count(self) -> int:
        return len(self._subscriptions)

    def add(self, subscription: dict) -> None:
        with self._lock:
            endpoint = subscription.get("endpoint")
            self._subscriptions = [s for s in self._subscriptions if s.get("endpoint") != endpoint]
            self._subscriptions.append(subscription)
            self._save()

    def _send_all(self, payload: dict) -> None:
        data = json.dumps(payload, ensure_ascii=False)
        with self._lock:
            subscriptions = list(self._subscriptions)
        dead = []
        for sub in subscriptions:
            try:
                webpush(
                    sub,
                    data,
                    vapid_private_key=self._vapid,
                    vapid_claims={"sub": config.VAPID_SUBJECT},
                    ttl=24 * 3600,
                    headers={"Urgency": "high"},
                    timeout=15,
                )
            except WebPushException as exc:
                status = exc.response.status_code if exc.response is not None else None
                if status in (404, 410):
                    dead.append(sub.get("endpoint"))
                else:
                    log.warning("push failed (%s): %s", status, exc)
            except Exception:
                log.exception("push failed")
        if dead:
            with self._lock:
                self._subscriptions = [s for s in self._subscriptions if s.get("endpoint") not in dead]
                self._save()
            log.info("removed %d expired subscriptions", len(dead))

    async def send(self, payload: dict) -> None:
        # pywebpush is blocking (requests), keep it off the event loop.
        await asyncio.to_thread(self._send_all, payload)

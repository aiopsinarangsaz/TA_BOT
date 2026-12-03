"""Outbox worker: delivers queued notifications and records the result of every send."""
from __future__ import annotations

import asyncio
import logging

from aiogram import Bot
from aiogram.exceptions import (TelegramBadRequest, TelegramForbiddenError, TelegramNetworkError,
                                TelegramRetryAfter)
from sqlalchemy import select

from .db.models import Chat, Notification
from .tg.kb import kb_rows
from .ui import htmlfmt
from .ui.fa import utcnow

log = logging.getLogger("outbox")
MAX_ATTEMPTS = 5


class Outbox:
    def __init__(self, app):
        self.app = app
        self._kick = asyncio.Event()
        self._lock = asyncio.Lock()

    def kick(self) -> None:
        self._kick.set()

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self.flush()
            except Exception:  # noqa: BLE001
                log.exception("outbox flush failed")
            self._kick.clear()
            try:
                await asyncio.wait_for(self._wait(stop), timeout=5)
            except asyncio.TimeoutError:
                pass

    async def _wait(self, stop: asyncio.Event) -> None:
        kick = asyncio.create_task(self._kick.wait())
        st = asyncio.create_task(stop.wait())
        try:
            await asyncio.wait({kick, st}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            kick.cancel()
            st.cancel()

    async def flush(self, limit: int = 60) -> int:
        bot: Bot | None = self.app.bot
        if bot is None:
            return 0
        async with self._lock:
            sent = 0
            async with self.app.sessionmaker() as s:
                rows = (await s.execute(select(Notification).where(Notification.status == "pending")
                                        .order_by(Notification.id).limit(limit))).scalars().all()
                for n in rows:
                    await self._send(bot, s, n)
                    sent += n.status == "sent"
                    await s.commit()
                    await asyncio.sleep(0.04)
            return sent

    async def _send(self, bot: Bot, s, n: Notification) -> None:
        n.attempts += 1
        if not n.tg_chat_id:
            n.status = "no_account"
            return
        markup = kb_rows(n.buttons)
        parts = htmlfmt.split_html(htmlfmt.sanitize(n.text)) or ["…"]
        try:
            msg = None
            for i, part in enumerate(parts):
                mk = markup if i == len(parts) - 1 else None
                try:
                    msg = await bot.send_message(n.tg_chat_id, part, reply_markup=mk)
                except TelegramBadRequest as e:
                    if "parse" in str(e).lower() or "entit" in str(e).lower():
                        msg = await bot.send_message(n.tg_chat_id, htmlfmt.strip_tags(part)[:4096], parse_mode=None,
                                                     reply_markup=mk)
                    else:
                        raise
            n.status = "sent"
            n.sent_at = utcnow()
            n.tg_message_id = msg.message_id if msg else None
            n.error = None
        except TelegramRetryAfter as e:
            n.error = f"retry after {e.retry_after}s"
            await asyncio.sleep(min(e.retry_after, 30))
        except TelegramForbiddenError as e:
            n.status = "failed"
            n.error = f"forbidden: {e.message}"[:500]
            if n.target_kind == "chat" and n.chat_id:
                chat = await s.get(Chat, n.chat_id)
                if chat:
                    chat.status = "removed"
        except TelegramNetworkError as e:
            n.error = f"network: {e}"[:500]
            if n.attempts >= MAX_ATTEMPTS:
                n.status = "failed"
        except TelegramBadRequest as e:
            n.status = "failed"
            n.error = f"bad request: {e.message}"[:500]
        except Exception as e:  # noqa: BLE001
            log.exception("send failed")
            n.error = repr(e)[:500]
            if n.attempts >= MAX_ATTEMPTS:
                n.status = "failed"

"""Injects `app` and the current staff account (`me`) into every handler."""
from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import TelegramObject
from aiogram.types import User as TgUser
from sqlalchemy import select

from ..db.models import User
from ..services.catalog import ADMIN
from ..ui.fa import utcnow

log = logging.getLogger("tg")


class Inject(BaseMiddleware):
    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
                      event: TelegramObject, data: dict[str, Any]) -> Any:
        data["app"] = self.app
        tg: TgUser | None = data.get("event_from_user")
        data["me"] = await self.load(tg) if tg and not tg.is_bot else None
        return await handler(event, data)

    async def load(self, tg: TgUser) -> User | None:
        async with self.app.sessionmaker() as s:
            me = (await s.execute(select(User).where(User.tg_id == tg.id))).scalar_one_or_none()
            if me is None and (tg.id in self.app.settings.admin_ids or self._demo_operator(tg.id)):
                me = await self._bootstrap_admin(s, tg)
            if me is None:
                return None
            if tg.id in self.app.settings.admin_ids and ADMIN not in (me.roles or []) and not self.app.settings.demo_mode:
                me.roles = list(me.roles or []) + [ADMIN]  # ADMIN_IDS always wins, even for an existing account
                await s.commit()
            if (tg.username or None) != me.tg_username:
                me.tg_username = tg.username or None
                await s.commit()
            return me if me.active else None

    def _demo_operator(self, tg_id: int) -> bool:
        if not self.app.settings.demo_mode:
            return False
        from ..services import demo
        return tg_id in demo.operators(self.app)

    async def _bootstrap_admin(self, s, tg: TgUser) -> User:
        """Telegram ids listed in ADMIN_IDS get an admin account on first contact."""
        from ..services.unit import Unit
        name = " ".join(x for x in (tg.first_name, tg.last_name) if x) or (tg.username or str(tg.id))
        me = User(full_name=name, roles=[ADMIN], tg_id=tg.id, tg_username=tg.username, active=True, linked_at=utcnow())
        s.add(me)
        await s.flush()
        u = Unit(self.app, s, me, "system")
        await u.emit("user.linked", f"{name} به‌عنوان مدیر سیستم (ADMIN_IDS) وارد شد", subject_user_id=me.id,
                     payload={"how": "admin_ids"})
        await s.commit()
        log.info("bootstrapped admin account %s", me.id)
        return me

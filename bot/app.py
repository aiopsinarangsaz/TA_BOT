"""Application container: settings, database, language model, outbox. Passed to handlers as `app`."""
from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncIterator

from aiogram import Bot
from sqlalchemy.ext.asyncio import AsyncSession

from .config import Settings
from .db.engine import create_schema, make_engine, make_sessionmaker
from .db.models import User
from .llm.router import LLMRouter
from .outbox import Outbox
from .services.unit import Unit
from .ui import fa


class App:
    def __init__(self, settings: Settings, llm: LLMRouter | None = None):
        self.settings = settings
        fa.set_timezone(settings.timezone)
        self.engine = make_engine(settings.database_url)
        self.sessionmaker = make_sessionmaker(self.engine)
        self.llm = llm if llm is not None else (LLMRouter(settings) if settings.providers else None)
        self.outbox = Outbox(self)
        self.bot: Bot | None = None
        self.bot_username: str = ""

    @property
    def llm_ready(self) -> bool:
        return self.llm is not None and self.llm.enabled

    async def init(self) -> None:
        await create_schema(self.engine)

    async def close(self) -> None:
        if self.llm is not None:
            await self.llm.close()
        await self.engine.dispose()

    @asynccontextmanager
    async def read(self) -> AsyncIterator[AsyncSession]:
        async with self.sessionmaker() as s:
            yield s

    @asynccontextmanager
    async def unit(self, actor_id: int | None = None, source: str = "menu") -> AsyncIterator[Unit]:
        async with self.sessionmaker() as s:
            actor = await s.get(User, actor_id) if actor_id else None
            u = Unit(self, s, actor, source)
            yield u
            await s.commit()
        self.outbox.kick()

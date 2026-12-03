"""Unit of work: one DB transaction that records events and queues notifications together.

Nothing is sent to Telegram inside a unit. Notifications are written to the outbox table in the
same transaction as the change, and the outbox worker delivers them after commit. That way every
message the bot sends is linked to the event that caused it, and a failed send is visible.
"""
from __future__ import annotations

from typing import Any, Iterable

from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import Chat, Event, Notification, User
from .catalog import primary_role

Buttons = list[list[tuple[str, str]]] | None


def pack_buttons(rows: Buttons) -> list | None:
    if not rows:
        return None
    return [[[t, d] for t, d in row] for row in rows]


class Unit:
    def __init__(self, app: Any, s: AsyncSession, actor: User | None, source: str = "menu"):
        self.app = app
        self.s = s
        self.actor = actor
        self.source = source
        self.chain_id: int | None = None
        self._sent: set[tuple[int, str, int]] = set()
        self.events: list[Event] = []

    @property
    def settings(self):
        return self.app.settings

    @property
    def actor_id(self) -> int | None:
        return self.actor.id if self.actor else None

    @property
    def actor_role(self) -> str | None:
        return primary_role(self.actor.roles) if self.actor else None

    async def emit(self, type_: str, summary: str = "", *, class_id: int | None = None,
                   session_id: int | None = None, student_id: int | None = None,
                   incident_id: int | None = None, subject_user_id: int | None = None,
                   payload: dict | None = None, chain_id: int | None = None,
                   parent: Event | None = None, actor_role: str | None = None) -> Event:
        ev = Event(type=type_, summary=summary, actor_id=self.actor_id,
                   actor_role=actor_role or self.actor_role, source=self.source,
                   class_id=class_id, session_id=session_id, student_id=student_id,
                   incident_id=incident_id, subject_user_id=subject_user_id, payload=payload or None,
                   parent_id=parent.id if parent else None)
        self.s.add(ev)
        await self.s.flush()
        chain = chain_id or (parent.chain_id if parent else None) or self.chain_id or ev.id
        ev.chain_id = chain
        if self.chain_id is None:
            self.chain_id = chain
        self.events.append(ev)
        return ev

    async def to_user(self, ev: Event | None, user: User | None, text: str, buttons: Buttons = None,
                      audience: str = "", allow_actor: bool = False) -> Notification | None:
        if user is None:
            return None
        if not allow_actor and self.actor and user.id == self.actor.id:
            return None
        key = (ev.id if ev else 0, "u", user.id)
        if key in self._sent:
            return None
        self._sent.add(key)
        status = "pending" if (user.tg_id and user.active) else "no_account"
        n = Notification(event_id=ev.id if ev else None, target_kind="user", user_id=user.id,
                         tg_chat_id=user.tg_id, audience=audience, text=text,
                         buttons=pack_buttons(buttons), status=status)
        self.s.add(n)
        return n

    async def to_users(self, ev: Event | None, users: Iterable[User], text: str, buttons: Buttons = None,
                       audience: str = "") -> int:
        n = 0
        for user in users:
            if await self.to_user(ev, user, text, buttons, audience):
                n += 1
        return n

    async def to_chat(self, ev: Event | None, chat: Chat | None, text: str, buttons: Buttons = None,
                      audience: str = "") -> Notification | None:
        if chat is None or chat.status != "linked":
            return None
        key = (ev.id if ev else 0, "c", chat.id)
        if key in self._sent:
            return None
        self._sent.add(key)
        n = Notification(event_id=ev.id if ev else None, target_kind="chat", chat_id=chat.id,
                         tg_chat_id=chat.tg_chat_id, audience=audience or chat.purpose, text=text,
                         buttons=pack_buttons(buttons), status="pending")
        self.s.add(n)
        return n

    async def to_chats(self, ev: Event | None, chats: Iterable[Chat], text: str, buttons: Buttons = None,
                       audience: str = "") -> int:
        n = 0
        for c in chats:
            if await self.to_chat(ev, c, text, buttons, audience):
                n += 1
        return n

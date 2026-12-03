"""Staff accounts, invites (deep links), teams."""
from __future__ import annotations

import re
import secrets
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import Team, User
from ..ui.fa import latin, normalize, utcnow
from .catalog import ROLE_LABEL, roles_label
from .unit import Unit

INVITE_DAYS = 14


def norm_phone(p: str | None) -> str | None:
    if not p:
        return None
    d = re.sub(r"\D", "", latin(p))
    if d.startswith("0098"):
        d = d[4:]
    elif d.startswith("98") and len(d) >= 12:
        d = d[2:]
    if d.startswith("0"):
        d = d[1:]
    return d or None


def new_invite(user: User) -> str:
    user.invite_code = secrets.token_urlsafe(9).replace("-", "").replace("_", "")[:12]
    user.invite_expires = utcnow() + timedelta(days=INVITE_DAYS)
    return user.invite_code


async def create_user(u: Unit, full_name: str, roles: list[str], phone: str | None = None,
                      team_id: int | None = None, external_ref: str | None = None) -> User:
    user = User(full_name=full_name.strip(), roles=list(dict.fromkeys(roles)), phone=norm_phone(phone),
                team_id=team_id, external_ref=external_ref)
    new_invite(user)
    u.s.add(user)
    await u.s.flush()
    await u.emit("user.created", f"حساب {user.full_name} ({roles_label(user.roles)}) ساخته شد",
                 subject_user_id=user.id, payload={"roles": user.roles})
    return user


async def by_invite(s: AsyncSession, code: str) -> User | None:
    user = (await s.execute(select(User).where(User.invite_code == code))).scalar_one_or_none()
    if user and user.invite_expires and user.invite_expires < utcnow():
        return None
    return user


async def by_phone(s: AsyncSession, phone: str) -> User | None:
    p = norm_phone(phone)
    if not p:
        return None
    return (await s.execute(select(User).where(User.phone == p, User.tg_id.is_(None)))).scalars().first()


async def link(u: Unit, user: User, tg_id: int, tg_username: str | None, how: str) -> None:
    other = (await u.s.execute(select(User).where(User.tg_id == tg_id))).scalar_one_or_none()
    if other and other.id != user.id:
        other.tg_id = None
    user.tg_id = tg_id
    user.tg_username = tg_username
    user.linked_at = utcnow()
    user.invite_code = None
    user.invite_expires = None
    await u.s.flush()
    await u.emit("user.linked", f"{user.full_name} به تلگرام وصل شد ({how})", subject_user_id=user.id,
                 payload={"how": how})


async def set_roles(u: Unit, user: User, roles: list[str]) -> None:
    old = list(user.roles or [])
    user.roles = list(dict.fromkeys(roles))
    await u.emit("user.updated", f"نقش‌های {user.full_name}: {roles_label(old)} ← {roles_label(user.roles)}",
                 subject_user_id=user.id, payload={"old": old, "new": user.roles})


async def set_active(u: Unit, user: User, active: bool) -> None:
    user.active = active
    await u.emit("user.updated", f"{user.full_name} {'فعال' if active else 'غیرفعال'} شد", subject_user_id=user.id,
                 payload={"active": active})


async def create_team(u: Unit, name: str, head: User | None) -> Team:
    t = Team(name=name.strip(), head_id=head.id if head else None)
    u.s.add(t)
    await u.s.flush()
    if head:
        head.team_id = head.team_id or t.id
    await u.emit("team.updated", f"تیم «{t.name}» ساخته شد" + (f" با سرگروهی {head.full_name}" if head else ""),
                 subject_user_id=head.id if head else None, payload={"team": t.id})
    return t


async def set_team(u: Unit, user: User, team: Team | None) -> None:
    user.team_id = team.id if team else None
    await u.emit("team.updated", f"{user.full_name} {'به تیم ' + team.name + ' رفت' if team else 'از تیم خارج شد'}",
                 subject_user_id=user.id, payload={"team": team.id if team else None})


async def find_users(s: AsyncSession, text: str, role: str | None = None, limit: int = 10) -> list[User]:
    t = normalize(text).replace(" ", "")
    users = (await s.execute(select(User).where(User.active.is_(True)))).scalars().all()
    scored = []
    for x in users:
        if role and role not in (x.roles or []):
            continue
        n = normalize(x.full_name).replace(" ", "")
        if not t or t in n or n in t:
            scored.append((0 if n == t else 1, x.full_name, x))
    return [x for _, _, x in sorted(scored, key=lambda z: (z[0], z[1]))][:limit]


def role_name(r: str) -> str:
    return ROLE_LABEL.get(r, r)

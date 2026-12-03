"""Who is connected to what: teachers, mentors, head mentors, managers and chats of a class."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import Chat, ClassStaff, Enrollment, Klass, Student, Team, User
from .catalog import ADMIN, DEPUTY, HEAD


async def staff_of(s: AsyncSession, class_id: int, role: str) -> list[User]:
    rows = await s.execute(
        select(User).join(ClassStaff, ClassStaff.user_id == User.id)
        .where(ClassStaff.class_id == class_id, ClassStaff.role == role, ClassStaff.end_at.is_(None))
        .order_by(ClassStaff.id))
    return list(dict.fromkeys(rows.scalars().all()))


async def class_teacher(s: AsyncSession, class_id: int) -> User | None:
    t = await staff_of(s, class_id, "teacher")
    return t[0] if t else None


async def class_mentors(s: AsyncSession, class_id: int) -> list[User]:
    """Class-level mentors plus the mentors of every active student of the class."""
    out = await staff_of(s, class_id, "mentor")
    rows = await s.execute(
        select(User).join(Enrollment, Enrollment.mentor_id == User.id)
        .where(Enrollment.class_id == class_id, Enrollment.status == "active"))
    for u in rows.scalars().all():
        if u not in out:
            out.append(u)
    return out


async def active_enrollments(s: AsyncSession, class_id: int) -> list[tuple[Enrollment, Student]]:
    rows = await s.execute(
        select(Enrollment, Student).join(Student, Student.id == Enrollment.student_id)
        .where(Enrollment.class_id == class_id, Enrollment.status == "active")
        .order_by(Student.full_name))
    return [(e, st) for e, st in rows.all()]


async def student_mentor(s: AsyncSession, class_id: int, student_id: int) -> User | None:
    e = (await s.execute(select(Enrollment).where(Enrollment.class_id == class_id,
                                                  Enrollment.student_id == student_id))).scalar_one_or_none()
    if e and e.mentor_id:
        return await s.get(User, e.mentor_id)
    mentors = await staff_of(s, class_id, "mentor")
    return mentors[0] if mentors else None


async def team_ids_for_users(s: AsyncSession, users: list[User]) -> set[int]:
    ids = {u.team_id for u in users if u.team_id}
    head_ids = [u.id for u in users if HEAD in (u.roles or [])]
    if head_ids:
        rows = await s.execute(select(Team.id).where(Team.head_id.in_(head_ids)))
        ids |= set(rows.scalars().all())
    return ids


async def class_team_ids(s: AsyncSession, klass: Klass) -> set[int]:
    ids = await team_ids_for_users(s, await class_mentors(s, klass.id))
    if klass.team_id:
        ids.add(klass.team_id)
    return ids


async def heads_for_teams(s: AsyncSession, team_ids: set[int]) -> list[User]:
    if not team_ids:
        return []
    rows = await s.execute(select(User).join(Team, Team.head_id == User.id).where(Team.id.in_(team_ids)))
    return list(dict.fromkeys(u for u in rows.scalars().all() if u.active))


async def class_heads(s: AsyncSession, klass: Klass) -> list[User]:
    return await heads_for_teams(s, await class_team_ids(s, klass))


async def managers(s: AsyncSession) -> list[User]:
    rows = await s.execute(select(User).where(User.active.is_(True)))
    return [u for u in rows.scalars().all() if ADMIN in (u.roles or []) or DEPUTY in (u.roles or [])]


async def users_with_role(s: AsyncSession, role: str) -> list[User]:
    rows = await s.execute(select(User).where(User.active.is_(True)).order_by(User.full_name))
    return [u for u in rows.scalars().all() if role in (u.roles or [])]


async def chats(s: AsyncSession, purpose: str, class_id: int | None = None,
                team_ids: set[int] | None = None) -> list[Chat]:
    q = select(Chat).where(Chat.purpose == purpose, Chat.status == "linked")
    if class_id is not None:
        q = q.where(Chat.class_id == class_id)
    if team_ids is not None:
        if not team_ids:
            return []
        q = q.where(Chat.team_id.in_(team_ids))
    return list((await s.execute(q)).scalars().all())


async def team_of_head(s: AsyncSession, user: User) -> list[int]:
    rows = await s.execute(select(Team.id).where(Team.head_id == user.id))
    return list(rows.scalars().all())

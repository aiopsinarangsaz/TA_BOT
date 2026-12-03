"""Permissions and visibility. Every check runs on the server side against the database."""
from __future__ import annotations

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import ClassStaff, Enrollment, Klass, Team, User
from .catalog import ADMIN, DEPUTY, HEAD, MENTOR, TEACHER

# action -> roles that may do it at all (scope is checked separately)
ACTIONS: dict[str, tuple[str, ...]] = {
    "class.manage": (ADMIN, DEPUTY),
    "class.import": (ADMIN, DEPUTY),
    "class.holiday": (ADMIN, DEPUTY),
    "users.manage": (ADMIN, DEPUTY),
    "chats.manage": (ADMIN, DEPUTY),
    "settings": (ADMIN,),
    "announce.channel": (ADMIN, DEPUTY),
    "announce.class": (ADMIN, DEPUTY, HEAD, TEACHER),
    "announce.team": (ADMIN, DEPUTY, HEAD),
    "reports": (ADMIN, DEPUTY, HEAD),
    "incident.resolve": (ADMIN, DEPUTY, HEAD),
    "staff.teacher": (ADMIN, DEPUTY),
    "staff.mentor": (ADMIN, DEPUTY, HEAD),
    "enroll": (ADMIN, DEPUTY, HEAD),
    "session.cancel": (ADMIN, DEPUTY, HEAD, TEACHER, MENTOR),
    "session.report": (ADMIN, DEPUTY, TEACHER),
    "session.late": (ADMIN, DEPUTY, TEACHER),
    "session.reschedule": (ADMIN, DEPUTY, HEAD, TEACHER, MENTOR),
    "session.makeup": (ADMIN, DEPUTY, HEAD, TEACHER, MENTOR),
    "attendance.record": (ADMIN, DEPUTY, TEACHER),
    "attendance.prenotify": (ADMIN, DEPUTY, HEAD, MENTOR),
    "message.send": (ADMIN, DEPUTY, HEAD, MENTOR, TEACHER),
    "explain.request": (ADMIN, DEPUTY, HEAD, MENTOR, TEACHER),
    "persona.view": (ADMIN, DEPUTY, HEAD, MENTOR, TEACHER),
    "persona.note": (ADMIN, DEPUTY, HEAD, MENTOR, TEACHER),
    "content.post": (ADMIN, DEPUTY, TEACHER),
}


def can(user: User | None, action: str) -> bool:
    if user is None or not user.active:
        return False
    return any(r in (user.roles or []) for r in ACTIONS.get(action, ()))


def is_manager(user: User | None) -> bool:
    return bool(user and user.active and user.has(ADMIN, DEPUTY))


def direct_schedule_change(user: User, klass_teacher_id: int | None) -> bool:
    """Teachers, head mentors and managers change times directly; mentors send a request."""
    if user.has(ADMIN, DEPUTY, HEAD):
        return True
    return user.has(TEACHER) and klass_teacher_id == user.id


async def head_team_ids(s: AsyncSession, user: User) -> set[int]:
    rows = await s.execute(select(Team.id).where(Team.head_id == user.id))
    return set(rows.scalars().all())


async def team_member_ids(s: AsyncSession, team_ids: set[int]) -> set[int]:
    if not team_ids:
        return set()
    rows = await s.execute(select(User.id).where(User.team_id.in_(team_ids)))
    return set(rows.scalars().all())


async def visible_class_ids(s: AsyncSession, user: User) -> set[int] | None:
    """None means every class."""
    if is_manager(user):
        return None
    ids: set[int] = set()
    if user.has(TEACHER, MENTOR, HEAD):
        rows = await s.execute(select(ClassStaff.class_id).where(ClassStaff.user_id == user.id))
        ids |= set(rows.scalars().all())
    if user.has(MENTOR, HEAD):
        rows = await s.execute(select(Enrollment.class_id).where(Enrollment.mentor_id == user.id))
        ids |= set(rows.scalars().all())
    if user.has(HEAD):
        teams = await head_team_ids(s, user)
        members = await team_member_ids(s, teams) | {user.id}
        rows = await s.execute(select(Enrollment.class_id).where(Enrollment.mentor_id.in_(members)))
        ids |= set(rows.scalars().all())
        rows = await s.execute(select(ClassStaff.class_id).where(ClassStaff.user_id.in_(members)))
        ids |= set(rows.scalars().all())
        if teams:
            rows = await s.execute(select(Klass.id).where(Klass.team_id.in_(teams)))
            ids |= set(rows.scalars().all())
    return ids


async def visible_classes(s: AsyncSession, user: User, include_finished: bool = True) -> list[Klass]:
    ids = await visible_class_ids(s, user)
    q = select(Klass)
    if ids is not None:
        if not ids:
            return []
        q = q.where(Klass.id.in_(ids))
    if not include_finished:
        q = q.where(Klass.status.in_(("planned", "active")))
    q = q.order_by(Klass.status, Klass.title)
    return list((await s.execute(q)).scalars().all())


async def can_see_class(s: AsyncSession, user: User, class_id: int) -> bool:
    ids = await visible_class_ids(s, user)
    return ids is None or class_id in ids


async def visible_student_ids(s: AsyncSession, user: User) -> set[int] | None:
    if is_manager(user):
        return None
    class_ids = await visible_class_ids(s, user)
    ids: set[int] = set()
    if user.has(TEACHER) and class_ids:
        rows = await s.execute(select(Enrollment.student_id).where(Enrollment.class_id.in_(class_ids)))
        ids |= set(rows.scalars().all())
    mentors = {user.id}
    if user.has(HEAD):
        mentors |= await team_member_ids(s, await head_team_ids(s, user))
    rows = await s.execute(select(Enrollment.student_id).where(Enrollment.mentor_id.in_(mentors)))
    ids |= set(rows.scalars().all())
    if user.has(MENTOR, HEAD) and class_ids:
        staff_rows = await s.execute(select(ClassStaff.class_id).where(ClassStaff.user_id == user.id,
                                                                        ClassStaff.role == "mentor"))
        mentor_classes = set(staff_rows.scalars().all())
        if mentor_classes:
            rows = await s.execute(select(Enrollment.student_id).where(Enrollment.class_id.in_(mentor_classes)))
            ids |= set(rows.scalars().all())
    return ids


async def can_act_on_class(s: AsyncSession, user: User, class_id: int, action: str) -> bool:
    if not can(user, action):
        return False
    if is_manager(user):
        return True
    if not await can_see_class(s, user, class_id):
        return False
    if action in ("session.report", "session.late", "attendance.record", "content.post"):
        rows = await s.execute(select(ClassStaff.id).where(
            ClassStaff.class_id == class_id, ClassStaff.user_id == user.id, ClassStaff.role == "teacher",
            ClassStaff.end_at.is_(None)))
        return rows.first() is not None
    return True


async def scoped_user_ids(s: AsyncSession, user: User) -> set[int] | None:
    """People this user can see in reports (None = everyone)."""
    if is_manager(user):
        return None
    ids = {user.id}
    if user.has(HEAD):
        ids |= await team_member_ids(s, await head_team_ids(s, user))
    class_ids = await visible_class_ids(s, user) or set()
    if class_ids:
        rows = await s.execute(select(ClassStaff.user_id).where(ClassStaff.class_id.in_(class_ids)))
        ids |= set(rows.scalars().all())
        rows = await s.execute(select(Enrollment.mentor_id).where(Enrollment.class_id.in_(class_ids),
                                                                    Enrollment.mentor_id.is_not(None)))
        ids |= set(rows.scalars().all())
    return ids


def search_filter(column, text: str):
    parts = [p for p in text.split() if p]
    return or_(*[column.ilike(f"%{p}%") for p in parts]) if parts else None

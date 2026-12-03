"""Option providers for flows: classes, sessions, students and people the current user may pick."""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from ..db.models import Enrollment, Klass, Session, Student, Team, User
from ..services import access, audience, classes
from ..services.catalog import (CATEGORY_ICON, HEAD, MENTOR, ROLE_ICON, SESSION_KIND_LABEL, SESSION_STATUS_ICON,
                                primary_role)
from ..ui.fa import WEEKDAYS, fa_num, hm, jdate, local_now, to_local, utcnow, weekday_fa
from .wizard import Ctx


def class_label(k: Klass) -> str:
    return f"{CATEGORY_ICON.get(k.category, '')} {k.title} ({k.code})"


def session_btn(x: Session) -> str:
    loc = to_local(x.start_at)
    if x.status == "cancelled":  # its number went to the next session, so it is shown without one
        num_part = "لغوشده"
    else:
        num_part = f"ج{fa_num(x.seq) if x.seq else '–'}"
    kind = f" · {SESSION_KIND_LABEL[x.kind]}" if x.kind != "regular" else ""
    today = local_now().date()
    day = "امروز" if loc.date() == today else "فردا" if loc.date() == today + timedelta(days=1) else \
        "دیروز" if loc.date() == today - timedelta(days=1) else WEEKDAYS[weekday_fa(loc.date())]
    return f"{SESSION_STATUS_ICON.get(x.status, '')} {num_part} · {day} {jdate(loc.date(), with_weekday=False)} · {hm(x.start_at)}{kind}"


def user_label(u: User) -> str:
    return f"{ROLE_ICON.get(primary_role(u.roles), '')} {u.full_name}"


def classes_for(action: str, include_finished: bool = False):
    async def provider(ctx: Ctx, v: dict) -> list[tuple[str, str]]:
        async with ctx.app.read() as s:
            out = []
            for k in await access.visible_classes(s, ctx.me, include_finished):
                if await access.can_act_on_class(s, ctx.me, k.id, action):
                    out.append((class_label(k), str(k.id)))
            return out
    return provider


def sessions_for(mode: str):
    async def provider(ctx: Ctx, v: dict) -> list[tuple[str, str]]:
        cid = v.get("class")
        if not cid or cid == "-":
            return []
        now = utcnow()
        today = local_now().date()
        async with ctx.app.read() as s:
            ss = await classes.sessions_of(s, int(cid))
            if mode == "upcoming":
                ss = [x for x in ss if x.status == "scheduled" and x.start_at > now - timedelta(hours=1)][:12]
            elif mode == "cancelable":
                ss = [x for x in ss if x.status in ("scheduled", "started") and x.start_at > now - timedelta(days=3)][:12]
            elif mode == "today":
                ss = [x for x in ss if x.status in ("scheduled", "started") and to_local(x.start_at).date() == today]
            elif mode == "reportable":
                ss = [x for x in ss if x.status in ("scheduled", "started", "held")
                      and now - timedelta(days=14) < x.start_at < now + timedelta(hours=2)]
                ss.reverse()
            elif mode == "late":
                ss = [x for x in ss if x.status in ("started", "held", "scheduled")
                      and now - timedelta(days=14) < x.start_at < now + timedelta(hours=2)]
                ss.reverse()
            elif mode == "cancelled_open":
                made = {x.makeup_for_id for x in ss if x.makeup_for_id}
                ss = [x for x in ss if x.status == "cancelled" and x.id not in made and x.makeup_plan != "none"]
            return [(session_btn(x), str(x.id)) for x in ss]
    return provider


async def _my_student_filter(s, ctx: Ctx, class_id: int) -> set[int] | None:
    if access.is_manager(ctx.me) or await access.can_act_on_class(s, ctx.me, class_id, "attendance.record"):
        return None
    return await access.visible_student_ids(s, ctx.me)


def students_of_class():
    async def provider(ctx: Ctx, v: dict) -> list[tuple[str, str]]:
        cid = v.get("class")
        if not cid or cid == "-":
            return []
        async with ctx.app.read() as s:
            allowed = await _my_student_filter(s, ctx, int(cid))
            rows = await audience.active_enrollments(s, int(cid))
            return [(st.full_name, str(st.id)) for e, st in rows if allowed is None or st.id in allowed]
    return provider


def attendance_students():
    async def provider(ctx: Ctx, v: dict) -> list[tuple[str, str]]:
        sid = v.get("session")
        if not sid:
            return []
        async with ctx.app.read() as s:
            sess = await s.get(Session, int(sid))
            rows = await audience.active_enrollments(s, sess.class_id)
            return [(st.full_name, str(st.id)) for e, st in rows]
    return provider


def enrollments_in_scope():
    """'student — class' pairs. Value: '<enrollment id>.<p|s|g>' (category initial)."""
    async def provider(ctx: Ctx, v: dict) -> list[tuple[str, str]]:
        async with ctx.app.read() as s:
            allowed = await access.visible_student_ids(s, ctx.me)
            q = (select(Enrollment, Student, Klass).join(Student, Student.id == Enrollment.student_id)
                 .join(Klass, Klass.id == Enrollment.class_id).where(Enrollment.status == "active")
                 .order_by(Student.full_name))
            if int_or_none(v.get("class")):
                q = q.where(Enrollment.class_id == int_or_none(v.get("class")))
            out = []
            for e, st, k in (await s.execute(q)).all():
                if allowed is not None and st.id not in allowed:
                    continue
                if ctx.me.has(MENTOR) and not ctx.me.has(HEAD) and not access.is_manager(ctx.me) and e.mentor_id != ctx.me.id:
                    continue
                out.append((f"{st.full_name} — {k.title}", f"{e.id}.{k.category[0]}"))
            return out
    return provider


def users_with(role: str | None = None, exclude_self: bool = True, scoped: bool = False):
    async def provider(ctx: Ctx, v: dict) -> list[tuple[str, str]]:
        async with ctx.app.read() as s:
            rows = (await s.execute(select(User).where(User.active.is_(True)).order_by(User.full_name))).scalars().all()
            ids = await access.scoped_user_ids(s, ctx.me) if scoped else None
            out = []
            for u in rows:
                if role and role not in (u.roles or []):
                    continue
                if exclude_self and u.id == ctx.me.id:
                    continue
                if ids is not None and u.id not in ids and not u.has("admin", "deputy"):
                    continue
                out.append((user_label(u), str(u.id)))
            return out
    return provider


def teams():
    async def provider(ctx: Ctx, v: dict) -> list[tuple[str, str]]:
        async with ctx.app.read() as s:
            return [(f"🤝 {t.name}", str(t.id)) for t in (await s.execute(select(Team).order_by(Team.name))).scalars().all()]
    return provider


def static(items: list[tuple[str, str]]):
    async def provider(ctx: Ctx, v: dict) -> list[tuple[str, str]]:
        return items
    return provider


async def recipients(ctx: Ctx, v: dict) -> list[tuple[str, str]]:
    """Message recipients: people linked to the chosen class/student first, then everyone in scope."""
    async with ctx.app.read() as s:
        out: list[tuple[str, str]] = []
        seen = {ctx.me.id}

        def add(u: User | None, why: str) -> None:
            if u and u.active and u.id not in seen:
                seen.add(u.id)
                out.append((f"{user_label(u)} · {why}", str(u.id)))

        cid = v.get("class")
        if cid and cid != "-":
            k = await s.get(Klass, int(cid))
            add(await audience.class_teacher(s, k.id), "مدرس کلاس")
            sid = v.get("student")
            if sid and sid != "-":
                add(await audience.student_mentor(s, k.id, int(sid)), "منتور دانشجو")
            for m in await audience.class_mentors(s, k.id):
                add(m, "منتور کلاس")
            for h in await audience.class_heads(s, k):
                add(h, "سرگروه")
        if ctx.me.team_id:
            t = await s.get(Team, ctx.me.team_id)
            if t and t.head_id:
                add(await s.get(User, t.head_id), "سرگروه شما")
        for m in await audience.managers(s):
            add(m, "مدیریت")
        ids = await access.scoped_user_ids(s, ctx.me)
        for u in (await s.execute(select(User).where(User.active.is_(True)).order_by(User.full_name))).scalars().all():
            if ids is None or u.id in ids:
                add(u, "همکار")
        return out


def int_or_none(v: str | None) -> int | None:
    if v in (None, "", "-"):
        return None
    try:
        return int(str(v).split(".")[0])
    except ValueError:
        return None

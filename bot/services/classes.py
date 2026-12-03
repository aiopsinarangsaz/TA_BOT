"""Classes, their session timeline, staff assignments and enrollments."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import Attendance, ClassStaff, Enrollment, Klass, Session, Student, User
from ..ui import cards
from ..ui.fa import esc, fa_num, jdate, local_combine, to_local, utcnow, weekday_fa
from . import audience, prefs
from .catalog import CATEGORY_LABEL
from .unit import Unit


# ------------------------------------------------------------------ timeline
def parse_hhmm(s: str | None) -> time | None:
    if not s:
        return None
    try:
        h, m = s.strip().split(":")[:2]
        return time(int(h), int(m))
    except (ValueError, AttributeError):
        return None


def build_timeline(k: Klass, from_date: date | None = None, count: int | None = None) -> list[datetime]:
    """Session start times (naive UTC) from the weekly pattern."""
    t = parse_hhmm(k.start_time)
    if not (k.weekdays and t and (k.start_date or from_date)):
        return []
    d = from_date or k.start_date
    target = count if count is not None else k.planned_sessions
    if target is not None and target <= 0:
        return []
    if target is None and not k.end_date:
        return []
    out: list[datetime] = []
    for _ in range(900):
        if target is None and d > k.end_date:
            break
        if weekday_fa(d) in k.weekdays:
            out.append(local_combine(d, t))
            if target and len(out) >= target:
                break
        d += timedelta(days=1)
    return out


async def renumber(s: AsyncSession, class_id: int) -> None:
    rows = await s.execute(select(Session).where(Session.class_id == class_id, Session.status != "cancelled")
                           .order_by(Session.start_at))
    for i, sess in enumerate(rows.scalars().all(), 1):
        sess.seq = i


async def generate_sessions(s: AsyncSession, k: Klass, teacher_id: int | None) -> int:
    times = build_timeline(k)
    for st in times:
        s.add(Session(class_id=k.id, start_at=st, duration_min=k.duration_min or 90, teacher_id=teacher_id))
    await s.flush()
    await renumber(s, k.id)
    return len(times)


async def sessions_of(s: AsyncSession, class_id: int, include_cancelled: bool = True) -> list[Session]:
    q = select(Session).where(Session.class_id == class_id)
    if not include_cancelled:
        q = q.where(Session.status != "cancelled")
    return list((await s.execute(q.order_by(Session.start_at))).scalars().all())


async def regenerate_future(s: AsyncSession, k: Klass, teacher_id: int | None) -> int:
    """After the weekly pattern changed: rebuild future untouched sessions so the planned count still holds."""
    now = utcnow()
    future = (await s.execute(select(Session).where(
        Session.class_id == k.id, Session.status == "scheduled", Session.start_at > now,
        Session.kind == "regular"))).scalars().all()
    removable = []
    for sess in future:
        has_att = (await s.execute(select(Attendance.id).where(Attendance.session_id == sess.id))).first()
        if not has_att:
            removable.append(sess.id)
    if removable:
        await s.execute(delete(Session).where(Session.id.in_(removable)))
    kept = (await s.execute(select(func.count(Session.id)).where(
        Session.class_id == k.id, Session.status != "cancelled"))).scalar_one()
    need = (k.planned_sessions or 0) - kept
    start_from = max(k.start_date or now.date(), (to_local(now).date() + timedelta(days=1)))
    times = build_timeline(k, from_date=start_from, count=need) if need > 0 else []
    if not k.planned_sessions and k.end_date:
        times = [t for t in build_timeline(k, from_date=start_from, count=None)]
    for st in times:
        s.add(Session(class_id=k.id, start_at=st, duration_min=k.duration_min or 90, teacher_id=teacher_id))
    await s.flush()
    await renumber(s, k.id)
    return len(times)


def next_slot(k: Klass, after: datetime) -> datetime:
    """First weekly slot strictly after the given naive-UTC time."""
    t = parse_hhmm(k.start_time) or to_local(after).time().replace(second=0, microsecond=0)
    d = to_local(after).date() + timedelta(days=1)
    days = k.weekdays or [weekday_fa(to_local(after).date())]
    for _ in range(14):
        if weekday_fa(d) in days:
            return local_combine(d, t)
        d += timedelta(days=1)
    return after + timedelta(days=7)


async def last_active(s: AsyncSession, class_id: int) -> Session | None:
    return (await s.execute(select(Session).where(Session.class_id == class_id, Session.status != "cancelled")
                            .order_by(Session.start_at.desc()).limit(1))).scalar_one_or_none()


async def progress(s: AsyncSession, k: Klass) -> dict:
    sessions = await sessions_of(s, k.id)
    now = utcnow()
    active = [x for x in sessions if x.status != "cancelled"]
    held = [x for x in active if x.status == "held"]
    cancelled = [x for x in sessions if x.status == "cancelled"]
    upcoming = [x for x in active if x.status in ("scheduled", "started") and cards.end_time(x) >= now]
    nxt = upcoming[0] if upcoming else None
    pending_makeups = [x for x in cancelled if x.makeup_plan in ("later", "end") and not any(
        y.makeup_for_id == x.id for y in sessions)]
    return {
        "total": len(active), "held": len(held), "cancelled": len(cancelled), "upcoming": len(upcoming),
        "next": nxt, "next_is_last": bool(nxt and active and nxt.id == active[-1].id),
        "last": active[-1] if active else None, "pending_makeups": len(pending_makeups),
        "unreported": len([x for x in active if x.status in ("scheduled", "started") and cards.end_time(x) < now]),
    }


async def session_on(s: AsyncSession, class_id: int, d: date) -> list[Session]:
    sessions = await sessions_of(s, class_id)
    return [x for x in sessions if to_local(x.start_at).date() == d]


async def teacher_conflicts(s: AsyncSession, teacher_id: int | None, start: datetime, duration: int,
                            exclude_id: int | None = None) -> list[Session]:
    if not teacher_id:
        return []
    end = start + timedelta(minutes=duration)
    rows = await s.execute(select(Session).where(
        Session.teacher_id == teacher_id, Session.status.in_(("scheduled", "started")),
        Session.start_at > start - timedelta(hours=12), Session.start_at < end))
    out = []
    for x in rows.scalars().all():
        if x.id == exclude_id:
            continue
        if x.start_at < end and cards.end_time(x) > start:
            out.append(x)
    return out


# ------------------------------------------------------------------ creation / update
async def create_class(u: Unit, data: dict, teacher: User | None, mentor: User | None = None,
                       notify: bool = True) -> Klass:
    k = Klass(**data)
    if not k.status:
        k.status = "planned"
    u.s.add(k)
    await u.s.flush()
    if teacher:
        u.s.add(ClassStaff(class_id=k.id, user_id=teacher.id, role="teacher", created_by=u.actor_id))
    if mentor:
        u.s.add(ClassStaff(class_id=k.id, user_id=mentor.id, role="mentor", created_by=u.actor_id))
    n = await generate_sessions(u.s, k, teacher.id if teacher else None)
    ev = await u.emit("class.created", f"کلاس {k.title} ({k.code}) با {n} جلسه ثبت شد",
                      class_id=k.id, subject_user_id=teacher.id if teacher else None,
                      payload={"sessions": n, "category": k.category, "source": k.source})
    if notify:
        await announce_new_class(u, ev, k)
    return k


async def announce_new_class(u: Unit, ev, k: Klass) -> None:
    s = u.s
    teacher = await audience.class_teacher(s, k.id)
    mentors = await audience.class_mentors(s, k.id)
    prog = await progress(s, k)
    card = cards.class_card(k, teacher, mentors, prog)
    btn = [[("📚 مشاهده کلاس", f"cl:{k.id}")]]
    if teacher:
        await u.to_user(ev, teacher, "🆕 <b>کلاس جدید به شما سپرده شد</b>\n\n" + card, btn, "teacher")
    await u.to_users(ev, mentors, "🆕 <b>کلاس جدید در حوزه شما</b>\n\n" + card, btn, "mentor")
    team_ids = await audience.class_team_ids(s, k)
    staff_text = "🆕 <b>کلاس جدید ثبت شد</b>\n\n" + card
    await u.to_chats(ev, await audience.chats(s, "teachers"), staff_text)
    await u.to_chats(ev, await audience.chats(s, "mentor_team", team_ids=team_ids), staff_text)
    await u.to_chats(ev, await audience.chats(s, "management"), staff_text)
    await u.to_chats(ev, await audience.chats(s, "class", class_id=k.id),
                     "👋 <b>به کلاس خوش آمدید!</b>\n\n" + cards.public_class_card(k, teacher, prog["total"]))
    mode = await prefs.get(s, "channel_new_class")
    if mode == "all" or (mode == "group_semi" and k.category in ("group", "semi")):
        await u.to_chats(ev, await audience.chats(s, "announcements"),
                         cards.public_class_card(k, teacher, prog["total"]))


async def update_class(u: Unit, k: Klass, changes: dict, notify: bool = True) -> list[str]:
    """Apply field changes; rebuild future sessions when the weekly pattern changed."""
    changed = []
    for key, val in changes.items():
        if getattr(k, key) != val:
            changed.append(key)
            setattr(k, key, val)
    if not changed:
        return []
    pattern = {"weekdays", "start_time", "duration_min", "start_date", "end_date", "planned_sessions"}
    rebuilt = 0
    if pattern & set(changed):
        teacher = await audience.class_teacher(u.s, k.id)
        rebuilt = await regenerate_future(u.s, k, teacher.id if teacher else None)
    ev = await u.emit("class.updated", f"مشخصات کلاس {k.code} تغییر کرد: {', '.join(changed)}",
                      class_id=k.id, payload={"changed": changed, "rebuilt_sessions": rebuilt})
    if notify and pattern & set(changed):
        teacher = await audience.class_teacher(u.s, k.id)
        prog = await progress(u.s, k)
        text = ("✏️ <b>برنامه کلاس تغییر کرد</b>\n\n"
                + cards.class_card(k, teacher, await audience.class_mentors(u.s, k.id), prog))
        if teacher:
            await u.to_user(ev, teacher, text, [[("📚 مشاهده کلاس", f"cl:{k.id}")]], "teacher")
        await u.to_users(ev, await audience.class_mentors(u.s, k.id), text, None, "mentor")
        await u.to_chats(ev, await audience.chats(u.s, "class", class_id=k.id),
                         "🗓 <b>برنامه کلاس به‌روز شد</b>\n\n" + cards.public_class_card(k, teacher, prog["total"]))
    return changed


# ------------------------------------------------------------------ staff
async def change_teacher(u: Unit, k: Klass, new_teacher: User, from_session: Session | None, reason: str,
                         handover: str | None = None) -> None:
    s = u.s
    now = utcnow()
    old = await audience.class_teacher(s, k.id)
    if old and old.id == new_teacher.id:
        return
    rows = await s.execute(select(ClassStaff).where(ClassStaff.class_id == k.id, ClassStaff.role == "teacher",
                                                    ClassStaff.end_at.is_(None)))
    for cs in rows.scalars().all():
        cs.end_at = now
    from_dt = from_session.start_at if from_session else now
    s.add(ClassStaff(class_id=k.id, user_id=new_teacher.id, role="teacher", reason=reason,
                     from_seq=from_session.seq if from_session else None, created_by=u.actor_id))
    q = await s.execute(select(Session).where(Session.class_id == k.id, Session.start_at >= from_dt,
                                              Session.status.in_(("scheduled",))))
    moved = 0
    for sess in q.scalars().all():
        sess.teacher_id = new_teacher.id
        moved += 1
    from_txt = session_from_text(from_session)
    ev = await u.emit("staff.teacher_changed",
                      f"مدرس کلاس {k.code} از {old.full_name if old else '—'} به {new_teacher.full_name} تغییر کرد {from_txt}",
                      class_id=k.id, subject_user_id=new_teacher.id,
                      payload={"old": old.id if old else None, "new": new_teacher.id, "reason": reason,
                               "from_seq": from_session.seq if from_session else None, "sessions": moved})
    base = (f"🔄 <b>تغییر مدرس</b>\n{cards.class_title(k)}\n"
            f"از: {cards.name(old)}\nبه: <b>{cards.name(new_teacher)}</b>\n{from_txt}")
    if reason:
        base += f"\n📝 دلیل: {esc(reason)}"
    new_text = (f"👋 <b>کلاس جدید به شما سپرده شد</b> (جایگزین {cards.name(old)})\n{cards.class_title(k)}\n{from_txt}")
    if handover:
        new_text += f"\n\n📋 <b>خلاصه تحویل کلاس</b>\n{handover}"
    await u.to_user(ev, new_teacher, new_text, [[("📚 مشاهده کلاس", f"cl:{k.id}")]], "new_teacher")
    if old:
        await u.to_user(ev, old, f"ℹ️ <b>کلاس {esc(k.title)}</b> {from_txt} به {cards.name(new_teacher)} سپرده شد."
                        + (f"\n📝 {esc(reason)}" if reason else ""), None, "old_teacher")
    await u.to_users(ev, await audience.class_mentors(s, k.id), base, [[("📚 مشاهده کلاس", f"cl:{k.id}")]], "mentor")
    await u.to_users(ev, await audience.class_heads(s, k), base, None, "head")
    await u.to_chats(ev, await audience.chats(s, "teachers"), base)
    await u.to_chats(ev, await audience.chats(s, "mentor_team", team_ids=await audience.class_team_ids(s, k)), base)
    await u.to_chats(ev, await audience.chats(s, "management"), base)
    await u.to_chats(ev, await audience.chats(s, "class", class_id=k.id),
                     f"📢 <b>اطلاعیه کلاس {esc(k.title)}</b>\n{from_txt} مدرس کلاس <b>{cards.name(new_teacher)}</b> خواهند بود.")


def session_from_text(sess: Session | None) -> str:
    if not sess:
        return "از همین حالا"
    return f"از جلسه {fa_num(sess.seq or '')} ({jdate(sess.start_at)})"


async def set_class_mentor(u: Unit, k: Klass, mentor: User, reason: str = "") -> None:
    now = utcnow()
    rows = await u.s.execute(select(ClassStaff).where(ClassStaff.class_id == k.id, ClassStaff.role == "mentor",
                                                      ClassStaff.end_at.is_(None)))
    old = None
    for cs in rows.scalars().all():
        cs.end_at = now
        old = cs.user_id
    u.s.add(ClassStaff(class_id=k.id, user_id=mentor.id, role="mentor", reason=reason, created_by=u.actor_id))
    ev = await u.emit("staff.assigned", f"{mentor.full_name} منتور کلاس {k.code} شد", class_id=k.id,
                      subject_user_id=mentor.id, payload={"role": "mentor", "old": old})
    await u.to_user(ev, mentor, f"📌 شما منتور کلاس {cards.class_title(k)} شدید.", [[("📚 مشاهده کلاس", f"cl:{k.id}")]],
                    "mentor")


async def enroll(u: Unit, k: Klass, student: Student, mentor: User | None, reg_type: str | None = None,
                 notify: bool = True) -> Enrollment:
    e = (await u.s.execute(select(Enrollment).where(Enrollment.class_id == k.id,
                                                    Enrollment.student_id == student.id))).scalar_one_or_none()
    if e is None:
        e = Enrollment(class_id=k.id, student_id=student.id, mentor_id=mentor.id if mentor else None,
                       reg_type=reg_type or k.category, status="active")
        u.s.add(e)
    else:
        same = (e.status == "active" and (mentor is None or e.mentor_id == mentor.id)
                and (reg_type is None or e.reg_type == reg_type))
        if same:  # re-importing the same list must not announce the student again
            return e
        e.status = "active"
        e.mentor_id = mentor.id if mentor else e.mentor_id
        e.reg_type = reg_type or e.reg_type
    await u.s.flush()
    ev = await u.emit("enrollment.created",
                      f"{student.full_name} در کلاس {k.code} ثبت‌نام شد ({CATEGORY_LABEL.get(e.reg_type, e.reg_type)})",
                      class_id=k.id, student_id=student.id, subject_user_id=e.mentor_id,
                      payload={"reg_type": e.reg_type})
    if notify:
        text = (f"🧾 <b>ثبت‌نام جدید</b>\n🎓 {cards.name(student)}\n{cards.class_title(k)}\n"
                f"نوع ثبت‌نام: {CATEGORY_LABEL.get(e.reg_type, e.reg_type)}")
        if mentor:
            await u.to_user(ev, mentor, text + "\n🤝 منتور: شما", [[("🎓 پرونده دانشجو", f"st:{student.id}")]], "mentor")
        teacher = await audience.class_teacher(u.s, k.id)
        if teacher:
            await u.to_user(ev, teacher, text, None, "teacher")
    return e


async def change_mentor(u: Unit, e: Enrollment, new_mentor: User, reason: str, handover: str | None = None) -> None:
    s = u.s
    student = await s.get(Student, e.student_id)
    k = await s.get(Klass, e.class_id)
    old = await s.get(User, e.mentor_id) if e.mentor_id else None
    if old and old.id == new_mentor.id:
        return
    e.mentor_id = new_mentor.id
    ev = await u.emit("staff.mentor_changed",
                      f"منتور {student.full_name} در کلاس {k.code} از {old.full_name if old else '—'} به {new_mentor.full_name} تغییر کرد",
                      class_id=k.id, student_id=student.id, subject_user_id=new_mentor.id,
                      payload={"old": old.id if old else None, "new": new_mentor.id, "reason": reason})
    text = (f"🔄 <b>تغییر منتور</b>\n🎓 {cards.name(student)} · {cards.class_line(k)}\n"
            f"از: {cards.name(old)}\nبه: <b>{cards.name(new_mentor)}</b>" + (f"\n📝 {esc(reason)}" if reason else ""))
    new_text = f"👋 <b>دانشجوی جدید به شما سپرده شد</b>\n🎓 {cards.name(student)} · {cards.class_line(k)}"
    if handover:
        new_text += f"\n\n📋 <b>خلاصه تحویل</b>\n{handover}"
    await u.to_user(ev, new_mentor, new_text, [[("🎓 پرونده دانشجو", f"st:{student.id}")]], "new_mentor")
    if old:
        await u.to_user(ev, old, f"ℹ️ پیگیری {cards.name(student)} ({cards.class_line(k)}) به {cards.name(new_mentor)} سپرده شد.",
                        None, "old_mentor")
    teacher = await audience.class_teacher(s, k.id)
    if teacher:
        await u.to_user(ev, teacher, text, None, "teacher")
    heads = await audience.heads_for_teams(s, await audience.team_ids_for_users(s, [x for x in (old, new_mentor) if x]))
    await u.to_users(ev, heads, text, None, "head")
    await u.to_chats(ev, await audience.chats(s, "management"), text)


async def finish_class(u: Unit, k: Klass) -> None:
    s = u.s
    k.status = "finished"
    k.finished_at = utcnow()
    rows = await s.execute(select(Enrollment).where(Enrollment.class_id == k.id, Enrollment.status == "active"))
    for e in rows.scalars().all():
        e.status = "finished"
    prog = await progress(s, k)
    ev = await u.emit("class.finished", f"کلاس {k.title} ({k.code}) با {prog['held']} جلسه به پایان رسید",
                      class_id=k.id, payload={"held": prog["held"], "cancelled": prog["cancelled"]})
    teacher = await audience.class_teacher(s, k.id)
    staff = (f"🎓 <b>پایان کلاس</b>\n{cards.class_title(k)}\n👨‍🏫 {cards.name(teacher)}\n"
             f"✅ برگزارشده: {fa_num(prog['held'])} جلسه"
             + (f" · ❌ لغو: {fa_num(prog['cancelled'])}" if prog["cancelled"] else ""))
    btn = [[("📊 گزارش کلاس", f"rp:cl:{k.id}")]]
    if teacher:
        await u.to_user(ev, teacher, staff + "\n\nممنون از همراهی شما 🌱", None, "teacher")
    await u.to_users(ev, await audience.class_mentors(s, k.id), staff, None, "mentor")
    await u.to_users(ev, await audience.class_heads(s, k), staff, btn, "head")
    await u.to_chats(ev, await audience.chats(s, "teachers"), staff)
    await u.to_chats(ev, await audience.chats(s, "mentor_team", team_ids=await audience.class_team_ids(s, k)), staff)
    await u.to_chats(ev, await audience.chats(s, "management"), staff, btn)
    await u.to_chats(ev, await audience.chats(s, "class", class_id=k.id),
                     f"🎓 <b>دوره «{esc(k.title)}» به پایان رسید!</b>\nاز همراهی‌تان در این دوره سپاسگزاریم. "
                     "برای ادامه مسیر و ترم بعد، منتورتان با شما هماهنگ می‌کند. 🌟")
    if await prefs.get(s, "channel_finished_class"):
        await u.to_chats(ev, await audience.chats(s, "announcements"),
                         f"🎓 دوره <b>{esc(k.title)}</b> با موفقیت به پایان رسید.")


async def find_or_create_student(s: AsyncSession, full_name: str, phone: str | None = None,
                                 age_group: str | None = None) -> tuple[Student, bool]:
    q = select(Student).where(Student.full_name == full_name.strip())
    if phone:
        q = select(Student).where(Student.phone == phone.strip())
    st = (await s.execute(q)).scalars().first()
    if st:
        return st, False
    st = Student(full_name=full_name.strip(), phone=(phone or None), age_group=age_group)
    s.add(st)
    await s.flush()
    return st, True

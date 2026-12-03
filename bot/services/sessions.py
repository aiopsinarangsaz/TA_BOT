"""Everything that happens to a session: start, delay, attendance, cancellation, makeup, reschedule."""
from __future__ import annotations

from datetime import date, datetime, timedelta

from sqlalchemy import select

from ..db.models import Attendance, Event, Incident, Klass, Session, Student, User
from ..ui import cards
from ..ui.fa import esc, fa_num, jdate, jdt, minutes_fa, to_local, utcnow
from . import audience, classes, prefs
from .catalog import ADMIN, ATT_LABEL, DEPUTY, ORIGIN_LABEL
from .unit import Unit


class DomainError(Exception):
    """A rule was broken; the message is shown to the user as is."""


def head(k: Klass, sess: Session) -> str:
    return f"{cards.class_title(k)}\n🗓 {cards.session_label(sess)}"


async def _ctx(u: Unit, sess: Session) -> tuple[Klass, User | None]:
    k = await u.s.get(Klass, sess.class_id)
    teacher = await u.s.get(User, sess.teacher_id) if sess.teacher_id else await audience.class_teacher(u.s, k.id)
    return k, teacher


async def _staff_fanout(u: Unit, ev: Event, k: Klass, text: str, *, teacher: User | None = None,
                        mentors: bool = True, heads: bool = True, team_groups: bool = True,
                        teachers_group: bool = False, management: bool = True, buttons=None) -> None:
    s = u.s
    if teacher:
        await u.to_user(ev, teacher, text, buttons, "teacher")
    if mentors:
        await u.to_users(ev, await audience.class_mentors(s, k.id), text, buttons, "mentor")
    if heads:
        await u.to_users(ev, await audience.class_heads(s, k), text, buttons, "head")
    if team_groups:
        await u.to_chats(ev, await audience.chats(s, "mentor_team", team_ids=await audience.class_team_ids(s, k)), text)
    if teachers_group:
        await u.to_chats(ev, await audience.chats(s, "teachers"), text)
    if management:
        await u.to_chats(ev, await audience.chats(s, "management"), text)


async def _class_group(u: Unit, ev: Event, k: Klass, text: str) -> None:
    await u.to_chats(ev, await audience.chats(u.s, "class", class_id=k.id), text)


# ------------------------------------------------------------------ start / delay / held
async def announce_delay(u: Unit, sess: Session, minutes: int, note: str = "") -> Event:
    if sess.status not in ("scheduled", "started"):
        raise DomainError("این جلسه دیگر در برنامه نیست.")
    k, teacher = await _ctx(u, sess)
    sess.announced_delay_min = minutes
    ev = await u.emit("session.delay_announced", f"مدرس {minutes} دقیقه تأخیر اعلام کرد ({k.code})",
                      class_id=k.id, session_id=sess.id, subject_user_id=teacher.id if teacher else None,
                      payload={"minutes": minutes, "note": note})
    staff = f"⏳ <b>اعلام تأخیر مدرس</b>\n{head(k, sess)}\n👨‍🏫 {cards.name(teacher)} حدود <b>{minutes_fa(minutes)}</b> دیرتر می‌رسد."
    if note:
        staff += f"\n📝 {esc(note)}"
    await _staff_fanout(u, ev, k, staff, heads=False, team_groups=True)
    if await prefs.get(u.s, "class_group_delay_notice"):
        await _class_group(u, ev, k, f"⏳ <b>اطلاعیه</b>\nکلاس امروز «{esc(k.title)}» حدود {minutes_fa(minutes)} "
                                     f"دیرتر شروع می‌شود. ممنون از صبوری‌تان 🙏")
    return ev


async def mark_started(u: Unit, sess: Session, at: datetime | None = None) -> Event:
    if sess.status == "cancelled":
        raise DomainError("این جلسه لغو شده است.")
    if sess.status == "held":
        raise DomainError("این جلسه قبلاً «برگزارشده» ثبت شده.")
    k, teacher = await _ctx(u, sess)
    now = at or utcnow()
    sess.status = "started"
    sess.actual_start_at = now
    late = int((now - sess.start_at).total_seconds() // 60)
    ev = await u.emit("session.started", f"جلسه {fa_num(sess.seq or '')} کلاس {k.code} شروع شد", class_id=k.id, session_id=sess.id,
                      subject_user_id=teacher.id if teacher else None, payload={"late_min": max(late, 0)})
    if late >= u.settings.late_threshold_min:
        sess.teacher_late_min = late
        lev = await u.emit("session.teacher_late", f"شروع جلسه با {late} دقیقه تأخیر مدرس ({k.code})",
                           class_id=k.id, session_id=sess.id, subject_user_id=teacher.id if teacher else None,
                           payload={"minutes": late, "announced": sess.announced_delay_min}, parent=ev)
        txt = (f"⏱ <b>شروع با تأخیر</b>\n{head(k, sess)}\n👨‍🏫 {cards.name(teacher)} · تأخیر: <b>{minutes_fa(late)}</b>"
               + (f" (از قبل اعلام شده بود: {minutes_fa(sess.announced_delay_min)})" if sess.announced_delay_min else
                  " (از قبل اعلام نشده بود)"))
        await _staff_fanout(u, lev, k, txt, mentors=False, team_groups=False)
    if k.status == "planned":
        k.status = "active"
        await u.emit("class.started", f"کلاس {k.code} شروع شد", class_id=k.id, session_id=sess.id, parent=ev)
    return ev


async def record_teacher_late(u: Unit, sess: Session, minutes: int, note: str = "") -> Event:
    k, teacher = await _ctx(u, sess)
    sess.teacher_late_min = minutes
    ev = await u.emit("session.teacher_late", f"تأخیر {minutes} دقیقه‌ای مدرس ثبت شد ({k.code})",
                      class_id=k.id, session_id=sess.id, subject_user_id=teacher.id if teacher else None,
                      payload={"minutes": minutes, "note": note, "self_reported": bool(teacher and u.actor_id == teacher.id)})
    txt = f"⏱ <b>تأخیر مدرس ثبت شد</b>\n{head(k, sess)}\n👨‍🏫 {cards.name(teacher)} · {minutes_fa(minutes)}"
    if note:
        txt += f"\n📝 {esc(note)}"
    await _staff_fanout(u, ev, k, txt, mentors=False, team_groups=False)
    return ev


async def mark_held(u: Unit, sess: Session, attendance: dict[int, tuple[str, int | None]] | None = None,
                    note: str = "") -> Event:
    if sess.status == "cancelled":
        raise DomainError("این جلسه لغو شده است؛ اگر برگزار شده، اول پرونده لغو را اصلاح کنید.")
    k, teacher = await _ctx(u, sess)
    now = utcnow()
    first_report = sess.status != "held"
    sess.status = "held"
    sess.reported_at = now
    sess.reported_by = u.actor_id
    sess.not_reported = False
    if not sess.actual_start_at:
        sess.actual_start_at = sess.start_at + timedelta(minutes=sess.teacher_late_min or 0)
    sess.ended_at = sess.ended_at or min(now, cards.end_time(sess) + timedelta(minutes=sess.teacher_late_min or 0))
    if note:
        sess.notes = note
    ev = await u.emit("session.held", f"جلسه {fa_num(sess.seq or '')} کلاس {k.code} برگزار شد", class_id=k.id, session_id=sess.id,
                      subject_user_id=teacher.id if teacher else None,
                      payload={"attendance": {str(k_): v[0] for k_, v in (attendance or {}).items()}, "note": note})
    if k.status == "planned":
        k.status = "active"
        await u.emit("class.started", f"کلاس {k.code} شروع شد", class_id=k.id, session_id=sess.id, parent=ev)
    if attendance:
        summary = {"present": 0, "absent": 0, "late": 0, "excused": 0}
        for student_id, (status, late_min) in attendance.items():
            await record_attendance(u, sess, student_id, status, late_min, parent=ev)
            summary[status] = summary.get(status, 0) + 1
        ev.payload = {**(ev.payload or {}), "summary": summary}
    # close open "not reported" incidents for this session
    rows = await u.s.execute(select(Incident).where(Incident.session_id == sess.id, Incident.kind == "not_reported",
                                                    Incident.status.in_(("open", "verifying", "unverified"))))
    for inc in rows.scalars().all():
        inc.status = "resolved"
        inc.verified_origin = "held"
        inc.resolution = "مدرس برگزاری جلسه را گزارش کرد"
        inc.closed_at = now
        await u.emit("incident.resolved", f"پرونده عدم گزارش #{inc.id} با گزارش مدرس بسته شد", class_id=k.id,
                     session_id=sess.id, incident_id=inc.id, chain_id=inc.chain_id)
    if first_report:
        await maybe_finish(u, k, parent=ev)
    return ev


async def maybe_finish(u: Unit, k: Klass, parent: Event | None = None) -> bool:
    prog = await classes.progress(u.s, k)
    if k.status in ("finished", "cancelled"):
        return False
    if prog["total"] and prog["held"] >= prog["total"] and not prog["pending_makeups"]:
        await classes.finish_class(u, k)
        return True
    return False


# ------------------------------------------------------------------ attendance
async def record_attendance(u: Unit, sess: Session, student_id: int, status: str, late_min: int | None = None,
                            parent: Event | None = None, note: str = "") -> Attendance:
    s = u.s
    k = await s.get(Klass, sess.class_id)
    student = await s.get(Student, student_id)
    att = (await s.execute(select(Attendance).where(Attendance.session_id == sess.id,
                                                    Attendance.student_id == student_id))).scalar_one_or_none()
    prenotified = bool(att and att.notified)
    if att is None:
        att = Attendance(session_id=sess.id, student_id=student_id, status=status)
        s.add(att)
    if status == "absent" and prenotified:
        status = "excused"
    att.status = status
    att.late_min = late_min if status == "late" else None
    att.reported_by = u.actor_id
    att.source_role = u.actor_role
    if note:
        att.note = note
    if att.notified is None:
        att.notified = False if status in ("absent", "late") else None
    await s.flush()
    if status == "present" or (status == "excused" and prenotified):
        return att
    mentor = await audience.student_mentor(s, k.id, student_id)
    if status == "absent" and not prenotified:
        ev = await u.emit("attendance.unnotified", f"{student.full_name} بدون اطلاع قبلی در جلسه {fa_num(sess.seq or '')} کلاس {k.code} غایب بود",
                          class_id=k.id, session_id=sess.id, student_id=student_id,
                          subject_user_id=mentor.id if mentor else None, parent=parent)
        inc = Incident(kind="unnotified_absence", status="open", class_id=k.id, session_id=sess.id,
                       student_id=student_id, subject_user_id=mentor.id if mentor else None,
                       reported_by=u.actor_id, reporter_role=u.actor_role,
                       title=f"غیبت بدون اطلاع {student.full_name} — {k.title} جلسه {fa_num(sess.seq or '')}",
                       chain_id=ev.chain_id)
        s.add(inc)
        await s.flush()
        ev.incident_id = inc.id
        text = (f"🚷 <b>غیبت بدون اطلاع قبلی</b>\n🎓 {cards.name(student)}\n{head(k, sess)}\n\n"
                "این غیبت از قبل در ربات ثبت نشده بود. شما خبر داشتید؟")
        buttons = [[("✅ خبر داشتم (ثبت نکرده بودم)", f"ab:{att.id}:knew")],
                   [("📞 خبر نداشتم؛ پیگیری می‌کنم", f"ab:{att.id}:followed")],
                   [("❔ خبر نداشتم؛ هنوز پاسخی نگرفتم", f"ab:{att.id}:unknown")]]
        if mentor:
            await u.to_user(ev, mentor, text, buttons, "mentor")
        else:
            await u.to_chats(ev, await audience.chats(s, "management"), text + "\n⚠️ این دانشجو منتور ندارد.")
    elif status == "late":
        ev = await u.emit("attendance.late", f"{student.full_name} با {late_min or '?'} دقیقه تأخیر در جلسه {fa_num(sess.seq or '')} کلاس {k.code}",
                          class_id=k.id, session_id=sess.id, student_id=student_id, parent=parent,
                          subject_user_id=mentor.id if mentor else None, payload={"minutes": late_min})
        if mentor and not prenotified:
            await u.to_user(ev, mentor, f"⏰ <b>تأخیر دانشجو</b>\n🎓 {cards.name(student)} · {minutes_fa(late_min or 0)}\n{head(k, sess)}",
                            [[("🎓 پرونده دانشجو", f"st:{student_id}")]], "mentor")
    elif status == "absent":
        await u.emit("attendance.absent", f"{student.full_name} در جلسه {fa_num(sess.seq or '')} کلاس {k.code} غایب بود",
                     class_id=k.id, session_id=sess.id, student_id=student_id, parent=parent)
    return att


async def mentor_ack(u: Unit, att: Attendance, ack: str, note: str = "") -> Event:
    att.mentor_ack = ack
    if note:
        att.note = ((att.note or "") + "\n" + note).strip()
    if ack == "knew":
        att.notified = True
        att.status = "excused" if att.status == "absent" else att.status
    sess = await u.s.get(Session, att.session_id)
    k = await u.s.get(Klass, sess.class_id)
    student = await u.s.get(Student, att.student_id)
    inc = (await u.s.execute(select(Incident).where(Incident.session_id == sess.id, Incident.student_id == student.id,
                                                    Incident.kind == "unnotified_absence"))).scalars().first()
    label = {"knew": "منتور خبر داشت", "followed": "منتور خبر نداشت؛ در حال پیگیری", "unknown": "منتور خبر نداشت"}[ack]
    ev = await u.emit("attendance.mentor_ack", f"{label}: {student.full_name} ({k.code} جلسه {fa_num(sess.seq or '')})",
                      class_id=k.id, session_id=sess.id, student_id=student.id, incident_id=inc.id if inc else None,
                      chain_id=inc.chain_id if inc else None, payload={"ack": ack, "note": note})
    if inc:
        inc.data = {**(inc.data or {}), "mentor_ack": ack, "note": note}
        if ack == "knew":
            inc.status = "resolved"
            inc.resolution = "منتور از غیبت خبر داشت"
            inc.closed_at = utcnow()
        else:
            inc.status = "confirmed"
    return ev


async def prenotify(u: Unit, sess: Session, student: Student, kind: str, late_min: int | None, note: str) -> Event:
    """Mentor tells the bot in advance that a student will be absent or late."""
    s = u.s
    k = await s.get(Klass, sess.class_id)
    att = (await s.execute(select(Attendance).where(Attendance.session_id == sess.id,
                                                    Attendance.student_id == student.id))).scalar_one_or_none()
    if att is None:
        att = Attendance(session_id=sess.id, student_id=student.id, status="excused")
        s.add(att)
    att.status = "excused" if kind == "absent" else "late"
    att.late_min = late_min if kind == "late" else None
    att.notified = True
    att.reported_by = u.actor_id
    att.source_role = u.actor_role
    att.note = note or att.note
    await s.flush()
    what = "غیبت" if kind == "absent" else f"تأخیر ({minutes_fa(late_min or 0)})"
    ev = await u.emit("attendance.prenotified", f"اطلاع {what} {student.full_name} برای جلسه {fa_num(sess.seq or '')} کلاس {k.code}",
                      class_id=k.id, session_id=sess.id, student_id=student.id, payload={"kind": kind, "late_min": late_min,
                                                                                         "note": note})
    _, teacher = await _ctx(u, sess)
    text = f"📨 <b>اطلاع {what} دانشجو</b>\n🎓 {cards.name(student)}\n{head(k, sess)}\n🤝 از طرف: {cards.name(u.actor)}"
    if note:
        text += f"\n📝 {esc(note)}"
    if teacher:
        await u.to_user(ev, teacher, text, None, "teacher")
    return ev


# ------------------------------------------------------------------ cancellation / makeup / reschedule
def makeup_text(plan: str | None, makeup: Session | None) -> str:
    if makeup is not None:
        return f"🔁 جلسه جبرانی: <b>{jdt(makeup.start_at)}</b>"
    if plan == "end":
        return "🔁 جلسه جبرانی به انتهای دوره اضافه می‌شود."
    if plan == "later":
        return "🔁 زمان جلسه جبرانی به‌زودی اعلام می‌شود."
    return ""


async def cancel_session(u: Unit, sess: Session, origin: str, reason: str = "", makeup_plan: str = "later",
                         makeup_at: datetime | None = None, no_show: bool = False, parent: Event | None = None,
                         verify: bool | None = None) -> Incident:
    if sess.status == "cancelled":
        raise DomainError("این جلسه قبلاً لغو شده است.")
    if sess.status == "held":
        raise DomainError("این جلسه «برگزارشده» ثبت شده و قابل لغو نیست.")
    s = u.s
    k, teacher = await _ctx(u, sess)
    now = utcnow()
    old_seq = sess.seq
    sess.status = "cancelled"
    sess.cancel_origin = origin
    sess.cancel_reason = reason or None
    sess.cancelled_at = now
    sess.cancelled_by = u.actor_id
    sess.makeup_plan = "scheduled" if makeup_at else makeup_plan
    await s.flush()
    await classes.renumber(s, k.id)
    sess.seq = old_seq
    inc = Incident(kind="cancellation", status="open", class_id=k.id, session_id=sess.id,
                   subject_user_id=teacher.id if teacher else None, reported_by=u.actor_id,
                   reporter_role=u.actor_role, claimed_origin=origin,
                   title=f"لغو {k.title} — جلسه {fa_num(old_seq or '')} ({jdate(sess.start_at)})",
                   description=reason or None, data={"no_show": no_show})
    s.add(inc)
    await s.flush()
    ev = await u.emit("session.cancelled",
                      f"جلسه {fa_num(old_seq or '')} کلاس {k.code} ({jdate(sess.start_at)}) لغو شد؛ منشأ اعلام‌شده: {ORIGIN_LABEL.get(origin, origin)}",
                      class_id=k.id, session_id=sess.id, incident_id=inc.id,
                      subject_user_id=teacher.id if teacher else None, parent=parent,
                      payload={"origin": origin, "reason": reason, "makeup_plan": makeup_plan, "no_show": no_show})
    inc.chain_id = ev.chain_id
    manager_academy = origin == "academy" and u.actor is not None and u.actor.has(ADMIN, DEPUTY)
    if verify is None:
        verify = bool(await prefs.get(s, "verification")) and not manager_academy
    makeup = None
    if makeup_at:
        makeup = await schedule_makeup(u, sess, makeup_at, parent=ev, notify=False)
    elif makeup_plan == "end":
        last = await classes.last_active(s, k.id)
        base = last.start_at if last else sess.start_at
        makeup = await schedule_makeup(u, sess, classes.next_slot(k, base), parent=ev, notify=False)
    mk = makeup_text(sess.makeup_plan, makeup)
    public = f"❌ <b>اطلاعیه لغو جلسه</b>\nجلسه {fa_num(old_seq or '')} کلاس «{esc(k.title)}» ({jdt(sess.start_at)}) برگزار نمی‌شود."
    if origin == "academy" and reason:
        public += f"\n📝 {esc(reason)}"
    if mk:
        public += "\n" + mk
    if not no_show:
        await _class_group(u, ev, k, public)
    origin_line = "🔎 منشأ: در حال صحت‌سنجی" if verify else f"منشأ: {ORIGIN_LABEL.get(origin, origin)}"
    staff = (f"❌ <b>لغو جلسه</b>\n{cards.class_title(k)}\n🗓 جلسه {fa_num(old_seq or '')} — {jdt(sess.start_at)}\n"
             f"👤 ثبت توسط: {cards.name(u.actor, with_role=True) if u.actor else 'سیستم'}\n{origin_line}")
    if no_show:
        staff += "\n🚫 دانشجو سر کلاس حاضر نشد."
    if mk:
        staff += "\n" + mk
    btn = [[("📚 مشاهده کلاس", f"cl:{k.id}")]]
    await _staff_fanout(u, ev, k, staff, teacher=teacher, teachers_group=False, buttons=btn)
    if no_show:
        for e, st in await audience.active_enrollments(s, k.id):
            await record_attendance(u, sess, st.id, "absent", parent=ev)
    if verify:
        from . import verification
        await verification.start(u, inc, sess, k, claimed=origin, parent=ev)
    else:
        inc.status = "confirmed"
        inc.verified_origin = origin
        sess.cancel_origin_verified = origin
    return inc


async def schedule_makeup(u: Unit, cancelled: Session, start_at: datetime, parent: Event | None = None,
                          notify: bool = True) -> Session:
    s = u.s
    k, teacher = await _ctx(u, cancelled)
    current_teacher = await audience.class_teacher(s, k.id)
    mk = Session(class_id=k.id, kind="makeup", makeup_for_id=cancelled.id, start_at=start_at,
                 duration_min=cancelled.duration_min, teacher_id=(current_teacher or teacher).id if (current_teacher or teacher) else None)
    s.add(mk)
    cancelled.makeup_plan = "scheduled"
    await s.flush()
    await classes.renumber(s, k.id)
    if k.status == "finished":
        k.status = "active"
        k.finished_at = None
    ev = await u.emit("session.makeup_scheduled",
                      f"جبرانی جلسه لغوشده {cancelled.seq} کلاس {k.code}: {jdt(start_at)}",
                      class_id=k.id, session_id=mk.id, parent=parent,
                      payload={"for_session": cancelled.id, "start": start_at.isoformat()})
    if notify:
        public = (f"🔁 <b>جلسه جبرانی</b>\nکلاس «{esc(k.title)}»\nجبرانِ جلسه {jdate(cancelled.start_at)}: "
                  f"<b>{jdt(start_at)}</b>")
        await _class_group(u, ev, k, public)
        staff = f"🔁 <b>جلسه جبرانی تعیین شد</b>\n{cards.class_title(k)}\nبه‌جای {jdt(cancelled.start_at)}\n⏭ <b>{jdt(start_at)}</b>"
        await _staff_fanout(u, ev, k, staff, teacher=mk.teacher_id and await s.get(User, mk.teacher_id),
                            heads=False, buttons=[[("📚 مشاهده کلاس", f"cl:{k.id}")]])
    return mk


async def reschedule(u: Unit, sess: Session, new_start: datetime, reason: str = "", parent: Event | None = None) -> Event:
    if sess.status not in ("scheduled",):
        raise DomainError("فقط جلسه‌ای که هنوز برگزار نشده قابل جابجایی است.")
    s = u.s
    k, teacher = await _ctx(u, sess)
    old = sess.start_at
    sess.original_start_at = sess.original_start_at or old
    sess.start_at = new_start
    await s.flush()
    await classes.renumber(s, k.id)
    ev = await u.emit("session.rescheduled", f"جلسه کلاس {k.code} از {jdt(old)} به {jdt(new_start)} منتقل شد",
                      class_id=k.id, session_id=sess.id, parent=parent,
                      payload={"from": old.isoformat(), "to": new_start.isoformat(), "reason": reason})
    public = (f"🔀 <b>تغییر زمان جلسه</b>\nکلاس «{esc(k.title)}»\nجلسه {jdt(old)} ⬅️ به <b>{jdt(new_start)}</b> منتقل شد.")
    await _class_group(u, ev, k, public)
    staff = f"🔀 <b>جابجایی جلسه</b>\n{cards.class_title(k)}\nاز: {jdt(old)}\nبه: <b>{jdt(new_start)}</b>"
    if reason:
        staff += f"\n📝 {esc(reason)}"
    await _staff_fanout(u, ev, k, staff, teacher=teacher, heads=False, buttons=[[("📚 مشاهده کلاس", f"cl:{k.id}")]])
    return ev


async def add_extra(u: Unit, k: Klass, start_at: datetime, reason: str = "") -> Session:
    teacher = await audience.class_teacher(u.s, k.id)
    sess = Session(class_id=k.id, kind="extra", start_at=start_at, duration_min=k.duration_min,
                   teacher_id=teacher.id if teacher else None)
    u.s.add(sess)
    await u.s.flush()
    await classes.renumber(u.s, k.id)
    ev = await u.emit("session.extra_added", f"جلسه اضافه برای کلاس {k.code}: {jdt(start_at)}", class_id=k.id,
                      session_id=sess.id, payload={"reason": reason})
    await _class_group(u, ev, k, f"➕ <b>جلسه اضافه</b>\nکلاس «{esc(k.title)}»: <b>{jdt(start_at)}</b>")
    await _staff_fanout(u, ev, k, f"➕ <b>جلسه اضافه</b>\n{cards.class_title(k)}\n🗓 {jdt(start_at)}", teacher=teacher,
                        heads=False)
    return sess


async def holiday(u: Unit, d: date, reason: str, makeup_plan: str = "end") -> list[Incident]:
    rows = await u.s.execute(select(Session).where(Session.status == "scheduled").order_by(Session.start_at))
    targets = [x for x in rows.scalars().all() if to_local(x.start_at).date() == d]
    ev = await u.emit("holiday.applied", f"تعطیلی {jdate(d)}: {len(targets)} جلسه لغو شد", payload={
        "date": d.isoformat(), "reason": reason, "sessions": [x.id for x in targets]})
    out = []
    for sess in targets:
        out.append(await cancel_session(u, sess, "academy", reason, makeup_plan, parent=ev, verify=False))
    await u.to_chats(ev, await audience.chats(u.s, "management"),
                     f"🏖 <b>تعطیلی {jdate(d)}</b>\n{fa_num(len(targets))} جلسه لغو شد.\n📝 {esc(reason)}")
    return out


async def mark_not_reported(u: Unit, sess: Session) -> Incident:
    s = u.s
    k, teacher = await _ctx(u, sess)
    sess.not_reported = True
    inc = Incident(kind="not_reported", status="open", class_id=k.id, session_id=sess.id,
                   subject_user_id=teacher.id if teacher else None, reporter_role="system",
                   title=f"گزارش نشدن {k.title} — جلسه {fa_num(sess.seq or '')} ({jdate(sess.start_at)})")
    s.add(inc)
    await s.flush()
    ev = await u.emit("session.not_reported", f"برای جلسه {fa_num(sess.seq or '')} کلاس {k.code} ({jdt(sess.start_at)}) گزارشی ثبت نشد",
                      class_id=k.id, session_id=sess.id, incident_id=inc.id,
                      subject_user_id=teacher.id if teacher else None, actor_role="system")
    inc.chain_id = ev.chain_id
    if teacher:
        await u.to_user(ev, teacher, f"🕳 <b>گزارش این جلسه ثبت نشده</b>\n{head(k, sess)}\nلطفاً وضعیت را مشخص کنید:",
                        [[("✅ برگزار شد (حضور و غیاب)", f"ss:{sess.id}:held")],
                         [("❌ برگزار نشد", f"ss:{sess.id}:cancel")]], "teacher")
    staff = f"🕳 <b>عدم گزارش جلسه</b>\n{head(k, sess)}\n👨‍🏫 {cards.name(teacher)}"
    await u.to_chats(ev, await audience.chats(s, "management"), staff, [[("📂 پرونده", f"in:{inc.id}")]])
    if await prefs.get(s, "verification"):
        from . import verification
        await verification.start(u, inc, sess, k, claimed=None, parent=ev, include_teacher=False)
    return inc


def attendance_summary(rows: list[Attendance]) -> str:
    counts: dict[str, int] = {}
    for a in rows:
        counts[a.status] = counts.get(a.status, 0) + 1
    return " · ".join(f"{ATT_LABEL[k]}: {fa_num(v)}" for k, v in counts.items()) or "—"

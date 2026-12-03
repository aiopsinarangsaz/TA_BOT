"""Timed work: reminders, asking teachers about session status, chasing unreported sessions, expiring
verifications and explanations, day-before notices for first/last sessions, the daily digest and the
nightly persona refresh. Every message goes through a unit of work, so it is logged with its event.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from .db.models import Attendance, ContentPost, Enrollment, JobMark, Klass, Session, Student, User
from .services import access, audience, classes, explanations, personas, prefs, reports, sessions, verification
from .services.catalog import ADMIN, DEPUTY, HEAD, MENTOR, ORIGIN_LABEL, TEACHER
from .ui import cards
from .ui.fa import esc, fa_num, hm, jdate, jdt, local_combine, to_local, utcnow

log = logging.getLogger("scheduler")


class Scheduler:
    def __init__(self, app, interval: int = 60):
        self.app = app
        self.interval = interval
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _loop(self) -> None:
        await asyncio.sleep(5)
        while True:
            try:
                await self.tick()
            except Exception:  # noqa: BLE001
                log.exception("scheduler tick failed")
            await asyncio.sleep(self.interval)

    # ------------------------------------------------------------------ bookkeeping
    async def once(self, s, key: str) -> bool:
        """True the first time a key is seen (the mark is written in the caller's transaction)."""
        if await s.get(JobMark, key) is not None:
            return False
        s.add(JobMark(key=key))
        try:
            await s.flush()
        except IntegrityError:
            await s.rollback()
            return False
        return True

    # ------------------------------------------------------------------ the tick
    async def tick(self, now: datetime | None = None) -> None:
        now = now or utcnow()
        st = self.app.settings
        async with self.app.read() as s:
            q = select(Session).where(Session.status.in_(("scheduled", "started", "held")),
                                      Session.start_at > now - timedelta(days=2),
                                      Session.start_at < now + timedelta(days=2))
            ss = list((await s.execute(q.order_by(Session.start_at))).scalars().all())
        for x in ss:
            end = x.start_at + timedelta(minutes=x.duration_min)
            key = f"{x.id}:{int(x.start_at.timestamp())}"
            try:
                if x.status == "scheduled" and timedelta(0) < x.start_at - now <= timedelta(minutes=st.remind_before_min):
                    await self.remind(x.id, key)
                if x.status == "scheduled" and timedelta(minutes=st.ask_after_start_min) <= now - x.start_at < timedelta(minutes=60):
                    await self.ask_start(x.id, key)
                if x.status == "scheduled" and timedelta(minutes=15) <= now - x.start_at < timedelta(minutes=60) \
                        and not x.announced_delay_min:
                    await self.late_alert(x.id, key)
                if x.status in ("scheduled", "started") and timedelta(minutes=st.report_after_end_min) <= now - end < timedelta(hours=6):
                    await self.ask_report(x.id, key)
                if x.status in ("scheduled", "started") and now - end >= timedelta(minutes=st.not_reported_after_min) \
                        and not x.not_reported:
                    await self.not_reported(x.id, key)
                if x.status == "held" and st.content_reminders and timedelta(minutes=30) <= now - end < timedelta(hours=12):
                    await self.content_reminder(x.id, key)
            except Exception:  # noqa: BLE001
                log.exception("session job failed for %s", x.id)
        await self.day_before(now)
        async with self.app.unit(None, "scheduler") as u:
            await verification.expire_due(u)
            await explanations.remind_and_expire(u)
        local = to_local(now)
        if local.hour == st.digest_hour:
            await self.digest(local.date())
        if local.hour == 3:
            await self.refresh_personas(local.date())

    # ------------------------------------------------------------------ jobs
    async def remind(self, sid: int, key: str) -> None:
        async with self.app.unit(None, "scheduler") as u:
            if not await self.once(u.s, f"remind:{key}"):
                return
            x = await u.s.get(Session, sid)
            k = await u.s.get(Klass, x.class_id)
            teacher = await u.s.get(User, x.teacher_id) if x.teacher_id else await audience.class_teacher(u.s, k.id)
            ev = await u.emit("session.reminder", f"یادآوری جلسه {x.seq} کلاس {k.code} ({hm(x.start_at)})",
                              class_id=k.id, session_id=x.id, actor_role="system")
            pre = (await u.s.execute(select(Attendance, Student).join(Student, Student.id == Attendance.student_id)
                                     .where(Attendance.session_id == x.id, Attendance.notified.is_(True)))).all()
            note = ""
            if pre:
                note = "\n📨 اطلاع قبلی: " + "، ".join(f"{esc(st.full_name)} ({'تأخیر' if a.status == 'late' else 'غیبت'})"
                                                     for a, st in pre)
            head = f"🔔 <b>یادآوری جلسه</b>\n{cards.class_title(k)}\n🗓 جلسه {fa_num(x.seq or '–')} — امروز ساعت {hm(x.start_at)}"
            prog = await classes.progress(u.s, k)
            if prog.get("next_is_last") and prog["next"] and prog["next"].id == x.id:
                head += "\n🏁 این آخرین جلسه دوره است."
            await u.to_user(ev, teacher, head + note,
                            [[("⏳ دیرتر می‌رسم", f"f:delay:s={x.id}")], [("❌ برگزار نمی‌شود", f"f:cancel:s={x.id}")]],
                            "teacher")
            mentors = await audience.class_mentors(u.s, k.id)
            await u.to_users(ev, mentors, head + note + f"\n👨‍🏫 {cards.name(teacher)}",
                             [[("📨 اطلاع غیبت دانشجو", f"f:prenotify:s={x.id}")]], "mentor")

    async def ask_start(self, sid: int, key: str) -> None:
        async with self.app.unit(None, "scheduler") as u:
            if not await self.once(u.s, f"ask:{key}"):
                return
            x = await u.s.get(Session, sid)
            k = await u.s.get(Klass, x.class_id)
            teacher = await u.s.get(User, x.teacher_id) if x.teacher_id else await audience.class_teacher(u.s, k.id)
            ev = await u.emit("session.status_asked", f"از مدرس پرسیده شد جلسه {x.seq} کلاس {k.code} شروع شده یا نه",
                              class_id=k.id, session_id=x.id, subject_user_id=teacher.id if teacher else None,
                              actor_role="system")
            rows = [[("▶️ بله، شروع شد", f"ss:{x.id}:start")], [("⏳ با تأخیر شروع می‌شود", f"ss:{x.id}:delay")]]
            if k.category == "private":
                rows.append([("🚫 دانشجو نیامد", f"ss:{x.id}:noshow")])
            rows.append([("❌ برگزار نمی‌شود", f"ss:{x.id}:cancel")])
            await u.to_user(ev, teacher, f"❓ <b>کلاس شروع شد؟</b>\n{cards.class_title(k)}\n🗓 جلسه {fa_num(x.seq or '–')} — "
                                         f"ساعت {hm(x.start_at)}", rows, "teacher")

    async def late_alert(self, sid: int, key: str) -> None:
        async with self.app.unit(None, "scheduler") as u:
            if not await self.once(u.s, f"late:{key}"):
                return
            x = await u.s.get(Session, sid)
            k = await u.s.get(Klass, x.class_id)
            teacher = await u.s.get(User, x.teacher_id) if x.teacher_id else None
            ev = await u.emit("session.status_asked", f"جلسه {x.seq} کلاس {k.code} ۱۵ دقیقه بعد از زمان شروع هنوز ثبت نشده",
                              class_id=k.id, session_id=x.id, subject_user_id=teacher.id if teacher else None,
                              actor_role="system", payload={"late_alert": True})
            text = (f"⚠️ <b>شروع جلسه ثبت نشده</b>\n{cards.class_title(k)}\n🗓 ساعت {hm(x.start_at)} · 👨‍🏫 {cards.name(teacher)}\n"
                    "۱۵ دقیقه از زمان کلاس گذشته و نه شروع ثبت شده، نه تأخیر اعلام شده. اگر خبری دارید ثبت کنید.")
            await u.to_users(ev, await audience.class_mentors(u.s, k.id), text,
                             [[("❌ ثبت لغو", f"f:cancel:s={x.id}"), ("📚 کلاس", f"cl:{k.id}")]], "mentor")

    async def ask_report(self, sid: int, key: str) -> None:
        async with self.app.unit(None, "scheduler") as u:
            if not await self.once(u.s, f"report:{key}"):
                return
            x = await u.s.get(Session, sid)
            k = await u.s.get(Klass, x.class_id)
            teacher = await u.s.get(User, x.teacher_id) if x.teacher_id else await audience.class_teacher(u.s, k.id)
            ev = await u.emit("session.status_asked", f"درخواست ثبت حضور و غیاب جلسه {x.seq} کلاس {k.code}",
                              class_id=k.id, session_id=x.id, subject_user_id=teacher.id if teacher else None,
                              actor_role="system")
            await u.to_user(ev, teacher, f"📝 <b>جلسه تمام شد؟</b>\n{cards.class_title(k)}\n🗓 جلسه {fa_num(x.seq or '–')} — "
                                         f"{jdt(x.start_at)}\nلطفاً برگزاری و حضور و غیاب را ثبت کنید.",
                            [[("✅ برگزار شد + حضور و غیاب", f"ss:{x.id}:held")], [("❌ برگزار نشد", f"ss:{x.id}:cancel")]],
                            "teacher")

    async def not_reported(self, sid: int, key: str) -> None:
        async with self.app.unit(None, "scheduler") as u:
            if not await self.once(u.s, f"nr:{key}"):
                return
            x = await u.s.get(Session, sid)
            if x.status not in ("scheduled", "started") or x.not_reported:
                return
            await sessions.mark_not_reported(u, x)

    async def content_reminder(self, sid: int, key: str) -> None:
        async with self.app.unit(None, "scheduler") as u:
            if not await self.once(u.s, f"content:{key}"):
                return
            if not await prefs.get(u.s, "content_reminders"):
                return
            x = await u.s.get(Session, sid)
            if (x.content_count or 0) > 0:
                return
            posted = (await u.s.execute(select(ContentPost).where(ContentPost.session_id == x.id))).scalars().first()
            if posted:
                return
            k = await u.s.get(Klass, x.class_id)
            if not await audience.chats(u.s, "class", class_id=k.id):
                return
            teacher = await u.s.get(User, x.teacher_id) if x.teacher_id else None
            if teacher is None or not teacher.has(TEACHER):
                return
            ev = await u.emit("content.missing", f"یادآوری ثبت محتوای جلسه {x.seq} کلاس {k.code}", class_id=k.id,
                              session_id=x.id, subject_user_id=teacher.id, actor_role="system")
            await u.to_user(ev, teacher, f"📚 <b>محتوای جلسه</b>\n{cards.class_title(k)}\n🗓 جلسه {fa_num(x.seq or '–')}\n"
                                         "اگر خلاصه، کد یا تکلیف این جلسه را بفرستید، پست مرتب‌شده‌اش را برای گروه کلاس می‌سازم.",
                            [[("📚 ثبت محتوا", f"ct:{x.id}")]], "teacher")

    async def day_before(self, now: datetime) -> None:
        """At 18:00 local: tomorrow's first sessions (class starting) and last sessions (class ending)."""
        local = to_local(now)
        if local.hour < 18:
            return
        tomorrow = local.date() + timedelta(days=1)
        start = local_combine(tomorrow, time(0, 0))
        async with self.app.read() as s:
            q = select(Session).where(Session.status == "scheduled", Session.start_at >= start,
                                      Session.start_at < start + timedelta(days=1))
            ss = list((await s.execute(q)).scalars().all())
        for x in ss:
            async with self.app.unit(None, "scheduler") as u:
                k = await u.s.get(Klass, x.class_id)
                active = [y for y in await classes.sessions_of(u.s, k.id) if y.status != "cancelled"]
                if not active:
                    continue
                is_first = active[0].id == x.id
                is_last = active[-1].id == x.id and len(active) > 1
                if not (is_first or is_last):
                    continue
                kind = "first" if is_first else "last"
                if not await self.once(u.s, f"{kind}:{x.id}:{tomorrow.isoformat()}"):
                    continue
                teacher = await u.s.get(User, x.teacher_id) if x.teacher_id else await audience.class_teacher(u.s, k.id)
                mentors = await audience.class_mentors(u.s, k.id)
                heads = await audience.class_heads(u.s, k)
                groups = await audience.chats(u.s, "class", class_id=k.id)
                when = f"فردا {jdate(x.start_at)} ساعت {hm(x.start_at)}"
                if is_first:
                    ev = await u.emit("class.starting_soon", f"اولین جلسه کلاس {k.code} فردا", class_id=k.id,
                                      session_id=x.id, actor_role="system")
                    staff = f"🚀 <b>شروع کلاس جدید</b>\n{cards.class_title(k)}\n🗓 {when}\n👨‍🏫 {cards.name(teacher)}"
                    public = f"🚀 <b>کلاس «{esc(k.title)}» {when} شروع می‌شود.</b>\nمنتظر دیدارتان هستیم 🌱"
                else:
                    ev = await u.emit("class.last_session_soon", f"آخرین جلسه کلاس {k.code} فردا", class_id=k.id,
                                      session_id=x.id, actor_role="system")
                    pend = (await classes.progress(u.s, k))["pending_makeups"]
                    staff = (f"🏁 <b>آخرین جلسه</b>\n{cards.class_title(k)}\n🗓 {when}" +
                             (f"\n⚠️ {fa_num(pend)} جلسه جبرانی هنوز زمان ندارد." if pend else ""))
                    public = f"🏁 جلسه {when}، <b>آخرین جلسه</b> کلاس «{esc(k.title)}» است."
                btn = [[("📚 کلاس", f"cl:{k.id}")]]
                await u.to_user(ev, teacher, staff, btn, "teacher")
                await u.to_users(ev, mentors, staff, btn, "mentor")
                await u.to_users(ev, heads, staff, btn, "head")
                await u.to_chats(ev, groups, public)
                if is_first:
                    await u.to_chats(ev, await audience.chats(u.s, "teachers"), staff)

    async def digest(self, day) -> None:
        async with self.app.unit(None, "scheduler") as u:
            if not await self.once(u.s, f"digest:{day.isoformat()}"):
                return
            start, end, _ = reports.period("today")
            o = await reports.overview(u.s, None, start, end)
            tomorrow = (await u.s.execute(select(Session).where(Session.status == "scheduled", Session.start_at >= end,
                                                                Session.start_at < end + timedelta(days=1)))).scalars().all()
            text = self.digest_text("🗞 <b>گزارش روزانه</b> — " + jdate(day), o, len(tomorrow))
            ev = await u.emit("digest.sent", f"گزارش روزانه {jdate(day)}", actor_role="system",
                              payload={k: v for k, v in o.items() if isinstance(v, (int, dict))})
            btn = [[("📊 داشبورد", "rp:ov:today"), ("⚖️ پرونده‌ها", "rp:in:open")]]
            await u.to_chats(ev, await audience.chats(u.s, "management"), text, btn)
            if await prefs.get(u.s, "managers_dm"):
                await u.to_users(ev, await audience.managers(u.s), text, btn, "managers")
            for h in await audience.users_with_role(u.s, HEAD):
                if h.has(ADMIN, DEPUTY):
                    continue
                ids = await access.visible_class_ids(u.s, h)
                oh = await reports.overview(u.s, ids, start, end)
                if oh["sessions"] == 0 and oh["open_incidents"] == 0:
                    continue
                await u.to_user(ev, h, self.digest_text(f"🗞 <b>گزارش روزانه تیم شما</b> — {jdate(day)}", oh, None), btn, "head")

    @staticmethod
    def digest_text(title: str, o: dict, tomorrow: int | None) -> str:
        lines = [title, cards.LINE,
                 f"🗓 جلسات امروز: {fa_num(o['sessions'])} · ✅ برگزار {fa_num(o['held'])} · ❌ لغو {fa_num(o['cancelled'])}"]
        if o["cancel_by_origin"]:
            lines.append("   " + " · ".join(f"{ORIGIN_LABEL.get(k, k)} {fa_num(v)}" for k, v in o["cancel_by_origin"].items()))
        lines.append(f"⏱ تأخیر مدرس: {fa_num(o['teacher_late'])} · 🕳 گزارش‌نشده: {fa_num(o['unreported'])}")
        lines.append(f"🚷 غیبت بدون اطلاع: {fa_num(o['unnotified'])}")
        lines.append(f"📂 پرونده باز: {fa_num(o['open_incidents'])} (مغایرت {fa_num(o['disputed'])})")
        if tomorrow is not None:
            lines.append(f"⏭ جلسات فردا: {fa_num(tomorrow)}")
        return "\n".join(lines)

    async def refresh_personas(self, day) -> None:
        async with self.app.unit(None, "scheduler") as u:
            if not await self.once(u.s, f"persona:{day.isoformat()}"):
                return
            ks = (await u.s.execute(select(Klass).where(Klass.status.in_(("planned", "active"))))).scalars().all()
            for k in ks:
                await personas.get(u.s, "class", k.id)
            sids = {e.student_id for e in (await u.s.execute(select(Enrollment).where(Enrollment.status == "active"))).scalars()}
            for sid in sids:
                await personas.get(u.s, "student", sid)
            for usr in (await u.s.execute(select(User).where(User.active.is_(True)))).scalars().all():
                if usr.has(TEACHER):
                    await personas.get(u.s, "teacher", usr.id)
                if usr.has(MENTOR, HEAD):
                    await personas.get(u.s, "mentor", usr.id)



"""Demo academy for trying the bot: staff in every role, teams, classes of every kind, students and a history
of sessions with the incidents the bot is built for. Only for a separate demo database (DEMO_MODE=true)."""
from __future__ import annotations

import random
from datetime import timedelta

from sqlalchemy import select

from ..db.models import Klass, Session, Student, User, Verification
from ..ui.fa import local_now, utcnow, weekday_fa
from . import classes, explanations, requests, sessions, users, verification
from .catalog import DEPUTY, HEAD, MENTOR, TEACHER

STAFF = [
    ("مریم معاونی", [DEPUTY]),
    ("رضا سرگروه", [HEAD, MENTOR]), ("نگار سرگروه", [HEAD, MENTOR]),
    ("علی منتور", [MENTOR]), ("سارا منتور", [MENTOR]), ("پویا منتور", [MENTOR]), ("هانیه منتور", [MENTOR]),
    ("استاد احمدی", [TEACHER]), ("استاد کریمی", [TEACHER]), ("استاد رحیمی", [TEACHER]), ("استاد صادقی", [TEACHER]),
]
STUDENTS = [
    "آرین محمدی", "باران رضایی", "پارسا کاظمی", "ترانه حسینی", "جواد نوری", "حنانه امینی", "دانیال کریمی",
    "رها موسوی", "زهرا قاسمی", "سامان جعفری", "شیما احمدی", "صدرا رحمانی", "طاها مرادی", "عسل یوسفی",
    "فرهاد صالحی", "کیانا عباسی", "لیلا حیدری", "مهدی شریفی", "نازنین طاهری", "هومن بهرامی", "یاسمن کامرانی",
    "آرتین فرهادی", "بهار نظری", "پرهام اکبری", "ثنا رستمی", "دلارام شجاعی", "رادین مختاری", "سپیده خلیلی",
    "کوروش زمانی", "مانی سلطانی",
]


def _classes(today):
    wd = weekday_fa(today)
    d = lambda n: today + timedelta(days=n)  # noqa: E731
    w = lambda *xs: sorted({(wd + x) % 7 for x in xs})  # noqa: E731
    # code, title, course, category, delivery, days, time, minutes, start, sessions, teacher, mentor, students
    return [
        ("PY-101", "پایتون مقدماتی", "پایتون", "group", "online", w(0, 3), "16:30", 90, d(-21), 12, 7, 3, 6),
        ("AI-201", "هوش مصنوعی", "هوش مصنوعی", "semi", "in_person", w(1, 4), "18:00", 90, d(-28), 10, 8, 4, 3),
        ("WEB-110", "طراحی وب", "وب", "group", "hybrid", w(0, 2), "10:00", 90, d(-14), 16, 8, 5, 5),
        ("SCR-1", "اسکرچ کودکان", "اسکرچ", "private", "in_person", w(1), "17:00", 60, d(-35), 8, 9, 6, 1),
        ("PY-P3", "پایتون خصوصی", "پایتون", "private", "online", w(2), "19:00", 60, d(-10), 8, 8, 1, 1),
        ("DS-301", "علم داده", "علم داده", "group", "online", w(3, 5), "20:00", 90, d(5), 12, 10, 3, 4),
        ("ROB-2", "رباتیک", "رباتیک", "semi", "in_person", w(0), "12:00", 90, d(-63), 8, 9, 2, 2),
        ("GD-5", "گرافیک دیجیتال", "گرافیک", "group", "online", w(4), "15:00", 90, d(-7), 12, 10, 5, 4),
    ]


async def seed(app) -> dict:
    rnd = random.Random(7)
    today = local_now().date()
    people: list[User] = []
    async with app.unit(None, "demo") as u:
        for name, roles in STAFF:
            people.append(await users.create_user(u, name, roles))
        t1 = await users.create_team(u, "تیم رضا", people[1])
        t2 = await users.create_team(u, "تیم نگار", people[2])
        for i, team in ((1, t1), (3, t1), (4, t1), (2, t2), (5, t2), (6, t2)):
            people[i].team_id = team.id
        ids = [p.id for p in people]
    students = list(STUDENTS)
    rnd.shuffle(students)
    class_ids: dict[str, int] = {}
    for code, title, course, cat, dlv, days, at, mins, start, n, ti, mi, ns in _classes(today):
        async with app.unit(None, "demo") as u:
            teacher, mentor = await u.s.get(User, ids[ti]), await u.s.get(User, ids[mi])
            k = await classes.create_class(u, {
                "code": code, "title": title, "course_type": course, "category": cat, "delivery": dlv, "weekdays": days,
                "start_time": at, "duration_min": mins, "start_date": start, "planned_sessions": n, "source": "manual",
                "office": "ونک" if dlv != "online" else None}, teacher, mentor, notify=False)
            for _ in range(ns):
                st, _ = await classes.find_or_create_student(u.s, students.pop() if students else f"دانشجو {rnd.randint(100, 999)}")
                await classes.enroll(u, k, st, mentor, cat, notify=False)
            class_ids[code] = k.id
    now = utcnow()
    stats = {"held": 0, "cancelled": 0}

    async def past(code):
        async with app.read() as s:
            ss = await classes.sessions_of(s, class_ids[code])
        return [x for x in ss if x.start_at + timedelta(minutes=x.duration_min) < now and x.status == "scheduled"]

    async def enrolled(s, cid):
        from ..db.models import Enrollment
        return list((await s.execute(select(Enrollment).where(Enrollment.class_id == cid))).scalars())

    async def hold(sess_id, late_teacher=0):
        async with app.read() as s:
            sess = await s.get(Session, sess_id)
            es = await enrolled(s, sess.class_id)
            actor = sess.teacher_id
        att = {}
        for e in es:
            r = rnd.random()
            att[e.student_id] = ("absent", None) if r < 0.08 else ("late", rnd.choice((5, 10, 15))) if r < 0.15 else ("present", None)
        async with app.unit(actor, "demo") as u:
            sess = await u.s.get(Session, sess_id)
            if late_teacher:
                await sessions.record_teacher_late(u, sess, late_teacher, "ترافیک")
            await sessions.mark_held(u, sess, att)
        stats["held"] += 1

    async def cancel(sess_id, actor, origin, reason, answers):
        async with app.unit(actor, "demo") as u:
            sess = await u.s.get(Session, sess_id)
            inc = await sessions.cancel_session(u, sess, origin, reason, "end")
            inc_id = inc.id
        async with app.read() as s:
            vs = (await s.execute(select(Verification).where(Verification.incident_id == inc_id,
                                                             Verification.status == "pending"))).scalars().all()
        for v in vs:
            ans = answers.get(v.verifier_role)
            if ans:
                async with app.unit(v.verifier_id, "demo") as u:
                    await verification.answer(u, await u.s.get(Verification, v.id), ans)
        stats["cancelled"] += 1
        return inc_id

    # PY-101: one confirmed cancellation (student), one disputed (claimed teacher, teacher says academy)
    ps = await past("PY-101")
    disputed = None
    for i, x in enumerate(ps):
        if i == 2:
            await cancel(x.id, ids[3], "student", "دانشجوها امتحان مدرسه داشتند",
                         {"teacher": "student", "head_mentor": "student", "mentor": "student"})
        elif i == 4:
            disputed = await cancel(x.id, ids[3], "teacher", "مدرس خبر داد نمی‌رسد",
                                    {"teacher": "academy", "head_mentor": "teacher"})
        else:
            await hold(x.id)
    # AI-201: all held, one with the teacher 10 minutes late; the last session is close
    for i, x in enumerate(await past("AI-201")):
        await hold(x.id, late_teacher=10 if i == 3 else 0)
    # WEB-110: the latest past session was never reported
    ps = await past("WEB-110")
    for x in ps[:-1]:
        await hold(x.id)
    if ps:
        async with app.unit(None, "scheduler") as u:
            await sessions.mark_not_reported(u, await u.s.get(Session, ps[-1].id))
    # SCR-1: teacher changed mid-course
    ps = await past("SCR-1")
    for x in ps:
        await hold(x.id)
    async with app.unit(ids[0], "demo") as u:
        k = await u.s.get(Klass, class_ids["SCR-1"])
        nxt = (await u.s.execute(select(Session).where(Session.class_id == k.id, Session.status == "scheduled")
                                 .order_by(Session.start_at))).scalars().first()
        await classes.change_teacher(u, k, await u.s.get(User, ids[10]), nxt, "استاد رحیمی به کلاس دیگری رفت")
    # ROB-2: every session held, so the class is finished
    for x in await past("ROB-2"):
        await hold(x.id)
    for code in ("PY-P3", "GD-5"):
        for x in await past(code):
            await hold(x.id)
    # upcoming: an absence told in advance, and a reschedule request waiting for the teacher
    async with app.unit(ids[3], "demo") as u:
        nxt = (await u.s.execute(select(Session).where(Session.class_id == class_ids["PY-101"], Session.status == "scheduled",
                                                       Session.start_at > now).order_by(Session.start_at))).scalars().first()
        es = await enrolled(u.s, class_ids["PY-101"])
        if nxt and es:
            await sessions.prenotify(u, nxt, await u.s.get(Student, es[0].student_id), "absent", None, "سفر خانوادگی")
    async with app.unit(ids[4], "demo") as u:
        nxt = (await u.s.execute(select(Session).where(Session.class_id == class_ids["WEB-110"], Session.status == "scheduled",
                                                       Session.start_at > now).order_by(Session.start_at))).scalars().first()
        if nxt:
            await requests.create(u, "reschedule", nxt, nxt.start_at + timedelta(days=1), "دانشجوها هفته امتحان دارند")
    if disputed:
        from ..db.models import Incident
        async with app.unit(ids[0], "demo") as u:
            inc = await u.s.get(Incident, disputed)
            await explanations.request(u, await u.s.get(User, ids[7]), "چرا گفتید لغو جلسه از طرف آکادمی بود؟", inc,
                                       class_id=inc.class_id)
    return {"staff": len(people), "classes": len(class_ids), "students": len(STUDENTS), **stats}


async def staff(app) -> list[User]:
    async with app.read() as s:
        return list((await s.execute(select(User).where(User.active.is_(True)).order_by(User.id))).scalars())

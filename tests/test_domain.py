from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select

from bot.db.models import (Attendance, Chat, Event, Explanation, Incident, Klass, Notification, Session, Student,
                           User, Verification)
from bot.services import classes, reports, sessions, users, verification
from bot.ui.fa import local_now, utcnow, weekday_fa

pytestmark = pytest.mark.asyncio


async def seed(app):
    """Admin, deputy, head mentor with team, mentor, teacher, chats, one private + one group class."""
    async with app.unit(None, "test") as u:
        admin = await users.create_user(u, "مدیر آکادمی", ["admin"])
        deputy = await users.create_user(u, "معاون آموزشی", ["deputy"])
        head = await users.create_user(u, "سرگروه یکم", ["head_mentor", "mentor"])
        mentor = await users.create_user(u, "منتور یکم", ["mentor"])
        teacher = await users.create_user(u, "استاد احمدی", ["teacher"])
        for i, x in enumerate((admin, deputy, head, mentor, teacher), start=100):
            x.tg_id = i
        team = await users.create_team(u, "تیم الف", head)
        mentor.team_id = team.id
        u.s.add_all([
            Chat(tg_chat_id=-1, title="مدیریت", purpose="management", status="linked"),
            Chat(tg_chat_id=-2, title="تیم الف", purpose="mentor_team", team_id=team.id, status="linked"),
            Chat(tg_chat_id=-3, title="کانال", purpose="announcements", status="linked"),
            Chat(tg_chat_id=-4, title="اساتید", purpose="teachers", status="linked"),
        ])
        start = local_now().date() - timedelta(days=3)
        k = await classes.create_class(u, {
            "code": "PY-1", "title": "پایتون مقدماتی", "category": "group", "weekdays": [weekday_fa(start),
                                                                                          (weekday_fa(start) + 2) % 7],
            "start_time": "16:30", "duration_min": 90, "start_date": start, "planned_sessions": 8}, teacher, None)
        u.s.add(Chat(tg_chat_id=-5, title="گروه PY-1", purpose="class", class_id=k.id, status="linked"))
        st, _ = await classes.find_or_create_student(u.s, "علی رضایی")
        await classes.enroll(u, k, st, mentor, "group")
        st2, _ = await classes.find_or_create_student(u.s, "سارا محمدی")
        await classes.enroll(u, k, st2, mentor, "group")
    return {"admin": admin, "deputy": deputy, "head": head, "mentor": mentor, "teacher": teacher, "class": k,
            "student": st, "student2": st2}


async def test_timeline_and_new_class_notifications(app):
    d = await seed(app)
    async with app.read() as s:
        ss = await classes.sessions_of(s, d["class"].id)
        assert len(ss) == 8
        assert [x.seq for x in ss] == list(range(1, 9))
        ev = (await s.execute(select(Event).where(Event.type == "class.created"))).scalar_one()
        notes = (await s.execute(select(Notification).where(Notification.event_id == ev.id))).scalars().all()
        audiences = {n.audience for n in notes}
        # teacher DM, teachers group, management, channel (group class) and team group (mentor not linked yet at creation)
        assert "teacher" in audiences and "announcements" in audiences and "management" in audiences


async def test_cancel_consensus_and_makeup(app):
    d = await seed(app)
    async with app.read() as s:
        sess = (await classes.sessions_of(s, d["class"].id))[3]
    async with app.unit(d["mentor"].id) as u:
        sess = await u.s.get(Session, sess.id)
        inc = await sessions.cancel_session(u, sess, "student", "بیماری دانشجو", "end")
        inc_id = inc.id
    async with app.read() as s:
        inc = await s.get(Incident, inc_id)
        assert inc.status == "verifying"
        vs = (await s.execute(select(Verification).where(Verification.incident_id == inc_id))).scalars().all()
        roles = sorted((v.verifier_role, v.status) for v in vs)
        assert ("mentor", "answered") in roles and ("teacher", "pending") in roles and ("head_mentor", "pending") in roles
        # blind: the teacher's question must not reveal the claimed origin
        n = (await s.execute(select(Notification).where(Notification.audience == "verify_teacher"))).scalar_one()
        assert "دانشجو" not in n.text
        assert "بیماری" not in n.text
        pending = [v for v in vs if v.status == "pending"]
        all_ss = await classes.sessions_of(s, d["class"].id)
        makeups = [x for x in all_ss if x.kind == "makeup"]
        assert len(makeups) == 1 and makeups[0].start_at > max(x.start_at for x in all_ss if x.kind == "regular")
        active = [x for x in all_ss if x.status != "cancelled"]
        assert [x.seq for x in active] == list(range(1, 9))
    for v in pending:
        async with app.unit(v.verifier_id) as u:
            v2 = await u.s.get(Verification, v.id)
            await verification.answer(u, v2, "student")
    async with app.read() as s:
        inc = await s.get(Incident, inc_id)
        assert inc.status == "confirmed" and inc.verified_origin == "student"
        sess = await s.get(Session, inc.session_id)
        assert sess.cancel_origin_verified == "student"
        chain = await reports.chain(s, inc.chain_id)
        types = [e.type for e, _ in chain]
        for t in ("session.cancelled", "session.makeup_scheduled", "verification.requested", "verification.answered",
                  "verification.consensus"):
            assert t in types, t


async def test_cancel_mismatch_explanations_and_resolution(app):
    d = await seed(app)
    async with app.read() as s:
        sess = (await classes.sessions_of(s, d["class"].id))[5]
    async with app.unit(d["teacher"].id) as u:
        inc = await sessions.cancel_session(u, await u.s.get(Session, sess.id), "teacher", "", "later")
        inc_id = inc.id
    async with app.read() as s:
        vs = (await s.execute(select(Verification).where(Verification.incident_id == inc_id,
                                                         Verification.status == "pending"))).scalars().all()
    answers = {"mentor": "student", "head_mentor": "teacher"}
    for v in vs:
        async with app.unit(v.verifier_id) as u:
            await verification.answer(u, await u.s.get(Verification, v.id), answers[v.verifier_role])
    async with app.read() as s:
        inc = await s.get(Incident, inc_id)
        assert inc.status == "disputed"
        exs = (await s.execute(select(Explanation).where(Explanation.incident_id == inc_id))).scalars().all()
        assert [e.target_id for e in exs] == [d["mentor"].id]
    async with app.unit(d["deputy"].id) as u:
        await verification.resolve(u, await u.s.get(Incident, inc_id), "teacher", "بررسی شد")
    async with app.read() as s:
        inc = await s.get(Incident, inc_id)
        assert inc.status == "resolved" and inc.verified_origin == "teacher"


async def test_attendance_unnotified_and_prenotified(app):
    d = await seed(app)
    async with app.read() as s:
        sess = (await classes.sessions_of(s, d["class"].id))[0]
    async with app.unit(d["mentor"].id) as u:
        await sessions.prenotify(u, await u.s.get(Session, sess.id), await u.s.get(Student, d["student2"].id),
                                 "absent", None, "سفر خانوادگی")
    async with app.unit(d["teacher"].id) as u:
        sx = await u.s.get(Session, sess.id)
        await sessions.mark_started(u, sx, at=sx.start_at + timedelta(minutes=12))
        await sessions.mark_held(u, sx, {d["student"].id: ("absent", None), d["student2"].id: ("absent", None)})
    async with app.read() as s:
        atts = {a.student_id: a for a in (await s.execute(select(Attendance))).scalars().all()}
        assert atts[d["student"].id].status == "absent" and atts[d["student"].id].notified is False
        assert atts[d["student2"].id].status == "excused" and atts[d["student2"].id].notified is True
        incs = (await s.execute(select(Incident).where(Incident.kind == "unnotified_absence"))).scalars().all()
        assert len(incs) == 1 and incs[0].student_id == d["student"].id
        sx = await s.get(Session, sess.id)
        assert sx.teacher_late_min == 12
        ov = await reports.overview(s, None, None, None)
        assert ov["held"] == 1 and ov["unnotified"] == 1 and ov["teacher_late"] == 1
        k = await s.get(Klass, d["class"].id)
        assert k.status == "active"


async def test_reschedule_request_flow(app):
    from bot.db.models import ChangeRequest
    from bot.services import requests
    d = await seed(app)
    async with app.read() as s:
        sess = [x for x in await classes.sessions_of(s, d["class"].id) if x.start_at > utcnow()][0]
    new_start = sess.start_at + timedelta(days=1)
    async with app.unit(d["mentor"].id) as u:
        req = await requests.create(u, "reschedule", await u.s.get(Session, sess.id), new_start, "هماهنگی با خانواده")
        rid = req.id
    async with app.unit(d["teacher"].id) as u:
        assert await requests.decide(u, await u.s.get(ChangeRequest, rid), True) == "approved"
    async with app.read() as s:
        sx = await s.get(Session, sess.id)
        assert sx.start_at == new_start and sx.original_start_at == sess.start_at


async def test_teacher_change_moves_future_sessions(app):
    d = await seed(app)
    async with app.unit(d["admin"].id) as u:
        t2 = await users.create_user(u, "استاد کریمی", ["teacher"])
        t2_id = t2.id
    async with app.read() as s:
        fut = [x for x in await classes.sessions_of(s, d["class"].id) if x.start_at > utcnow()]
    async with app.unit(d["admin"].id) as u:
        await classes.change_teacher(u, await u.s.get(Klass, d["class"].id), await u.s.get(User, t2_id),
                                     await u.s.get(Session, fut[0].id), "مرخصی")
    async with app.read() as s:
        ss = await classes.sessions_of(s, d["class"].id)
        assert all(x.teacher_id == t2_id for x in ss if x.start_at >= fut[0].start_at)
        assert all(x.teacher_id == d["teacher"].id for x in ss if x.start_at < fut[0].start_at)


async def test_not_reported_verification_marks_held(app):
    d = await seed(app)
    async with app.read() as s:
        sess = (await classes.sessions_of(s, d["class"].id))[0]
    async with app.unit(None, "scheduler") as u:
        inc = await sessions.mark_not_reported(u, await u.s.get(Session, sess.id))
        inc_id = inc.id
    async with app.read() as s:
        vs = (await s.execute(select(Verification).where(Verification.incident_id == inc_id))).scalars().all()
        assert {v.verifier_role for v in vs} == {"mentor", "head_mentor"}
    for v in vs:
        async with app.unit(v.verifier_id) as u:
            await verification.answer(u, await u.s.get(Verification, v.id), "held")
    async with app.read() as s:
        assert (await s.get(Session, sess.id)).status == "held"
        assert (await s.get(Incident, inc_id)).status == "confirmed"

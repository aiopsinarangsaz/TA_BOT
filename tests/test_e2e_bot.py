"""End-to-end tests through the real dispatcher with a fake Telegram API and a scripted language model."""
from __future__ import annotations

from datetime import timedelta

import pytest
import pytest_asyncio
from sqlalchemy import select

from bot.app import App
from bot.config import Settings
from bot.db.models import (Attendance, Chat, ContentPost, Enrollment, Event, Incident, Klass, Notification, Session,
                           Student, User, Verification)

from bot.scheduler import Scheduler
from bot.ui.fa import jdate_short, local_now, utcnow, weekday_fa, WEEKDAYS

from .conftest import FakeLLM
from .tgfake import Harness, fresh_dispatcher

pytestmark = pytest.mark.asyncio
ADMIN = 900
TEACHER = 901
MENTOR = 902
HEAD = 903
PARENT = 990
GROUP = -100500


@pytest_asyncio.fixture
async def tg(tmp_path):
    s = Settings(database_url=f"sqlite+aiosqlite:///{tmp_path / 'e2e.db'}", data_dir=tmp_path, scheduler_enabled=False,
                 admin_ids=frozenset({ADMIN}))
    app = App(s, llm=FakeLLM())
    await app.init()
    h = Harness(app, fresh_dispatcher(app))
    yield h
    await app.close()


def csv_for_today() -> bytes:
    """Two classes; the first one has a session today at 16:30 and started three days ago."""
    start = local_now().date() - timedelta(days=7)
    wd = WEEKDAYS[weekday_fa(local_now().date())]
    other = WEEKDAYS[(weekday_fa(local_now().date()) + 3) % 7]
    rows = [
        "کد کلاس,عنوان,نوع کلاس,نوع برگزاری,روزها,ساعت,مدت,تاریخ شروع,تعداد جلسات,مدرس,منتور,دانشجو",
        f"PY-101,پایتون مقدماتی,گروهی,آنلاین,{wd} و {other},16:30,90,{jdate_short(start)},12,استاد احمدی,منتور یکم,علی رضایی؛ سارا محمدی",
        f"AI-7,هوش مصنوعی,خصوصی,حضوری,{other},18:00,60,{jdate_short(start)},8,استاد احمدی,منتور یکم,نیما کاظمی",
    ]
    return "\n".join(rows).replace("؛", "،").encode("utf-8")


async def onboard(h: Harness) -> dict:
    """Admin signs in, imports classes, staff join with invite links, head mentor gets a team."""
    await h.send(ADMIN, "/start", name="Admin")
    assert "سلام" in h.last(ADMIN)
    await h.press(ADMIN, "ad:cls")
    await h.press(ADMIN, "ad:imp")
    await h.send_document(ADMIN, "classes.csv", csv_for_today())
    assert "پیش‌نمایش ورود" in h.last(ADMIN), h.last(ADMIN)
    assert "PY-101" in h.last(ADMIN) and "AI-7" in h.last(ADMIN)
    bid = next(b for b in h.buttons(ADMIN) if b.startswith("ad:ia:") and b.endswith(":n"))
    await h.press(ADMIN, bid)
    done = h.last(ADMIN)
    assert "ورود انجام شد" in done, done
    codes = {}
    async with h.app.read() as s:
        for u in (await s.execute(select(User))).scalars():
            codes[u.full_name] = u.invite_code
    await h.send(TEACHER, f"/start inv_{codes['استاد احمدی']}", name="Teacher")
    assert "خوش آمدید" in h.all_text(TEACHER)
    await h.send(MENTOR, f"/start inv_{codes['منتور یکم']}", name="Mentor")
    # head mentor is added through the UI form, with phone; then signs in by sharing the contact
    await h.press(ADMIN, "m:home")
    await h.press(ADMIN, "ad:people")
    await h.press(ADMIN, "f:newuser")
    await h.press(ADMIN, "wz:p:head_mentor")
    await h.press(ADMIN, "wz:p:mentor")
    await h.press(ADMIN, "wz:md")
    await h.send(ADMIN, "سرگروه یکم")
    await h.send(ADMIN, "09121234567")
    await h.press(ADMIN, "wz:sk")  # no team yet
    await h.press(ADMIN, "wz:ok:ok")
    assert "start=inv_" in h.last(ADMIN), h.last(ADMIN)
    await h.send(HEAD, "/start", name="Head")
    assert "شماره موبایل" in h.last(HEAD)
    await h.send_contact(HEAD, "+989121234567")
    assert "خوش آمدید" in h.all_text(HEAD)
    # team for the head mentor, mentor joins it
    await h.press(ADMIN, "m:home")
    await h.press(ADMIN, "ad:people")
    await h.press(ADMIN, "f:newteam")
    await h.send(ADMIN, "تیم الف")
    async with h.app.read() as s:
        head = (await s.execute(select(User).where(User.tg_id == HEAD))).scalar_one()
        mentor = (await s.execute(select(User).where(User.tg_id == MENTOR))).scalar_one()
        teacher = (await s.execute(select(User).where(User.tg_id == TEACHER))).scalar_one()
    await h.press(ADMIN, f"wz:p:{head.id}")
    await h.press(ADMIN, "wz:ok:ok")
    await h.press(ADMIN, "m:home")
    await h.press(ADMIN, "ad:people")
    await h.press(ADMIN, "ad:ul:mentor:0")
    await h.press(ADMIN, f"us:{mentor.id}")
    await h.press(ADMIN, f"ad:team:{mentor.id}")
    tid = next(b for b in h.buttons(ADMIN) if b.startswith(f"ad:ts:{mentor.id}:") and not b.endswith(":0"))
    await h.press(ADMIN, tid)
    async with h.app.read() as s:
        py = (await s.execute(select(Klass).where(Klass.code == "PY-101"))).scalar_one()
        ai = (await s.execute(select(Klass).where(Klass.code == "AI-7"))).scalar_one()
        head, mentor, teacher = (await s.get(User, head.id), await s.get(User, mentor.id), await s.get(User, teacher.id))
    return {"head": head, "mentor": mentor, "teacher": teacher, "py": py, "ai": ai}


async def link_class_group(h: Harness, kid: int) -> None:
    await h.bot_added(ADMIN, GROUP, "گروه پایتون ۱۰۱")
    async with h.app.read() as s:
        chat = (await s.execute(select(Chat).where(Chat.tg_chat_id == GROUP))).scalar_one()
    await h.press(ADMIN, f"gx:{chat.id}:class")
    await h.press(ADMIN, f"gc:{chat.id}:{kid}")
    assert "متصل شد" in h.last(ADMIN)


async def test_onboarding_import_and_invites(tg):
    h = tg
    d = await onboard(h)
    async with h.app.read() as s:
        n_sessions = len((await s.execute(select(Session).where(Session.class_id == d["py"].id))).scalars().all())
        assert n_sessions == 12
        st = (await s.execute(select(Student))).scalars().all()
        assert {x.full_name for x in st} >= {"علی رضایی", "سارا محمدی", "نیما کاظمی"}
        assert d["head"].tg_id == HEAD and d["head"].has("head_mentor")
        assert d["mentor"].team_id is not None
        ev_types = {e.type for e in (await s.execute(select(Event))).scalars()}
        assert {"import.applied", "class.created", "user.linked", "team.updated", "enrollment.created"} <= ev_types
    # notices from before the teacher joined are kept as "no account"; the welcome lists their classes instead
    await h.flush()
    assert "PY-101" in h.all_text(TEACHER) and "AI-7" in h.all_text(TEACHER)
    async with h.app.read() as s:
        n = (await s.execute(select(Notification).where(Notification.user_id == d["teacher"].id,
                                                        Notification.status == "no_account"))).scalars().all()
        assert n
    # every screen of the main menu opens for each role
    for uid in (ADMIN, TEACHER, MENTOR, HEAD):
        await h.send(uid, "/menu")
        for b in [x for x in h.buttons(uid) if x.startswith(("m:", "rp", "ad:")) and x != "m:home"]:
            await h.press(uid, b)
            assert "⛔️" not in h.last(uid), (uid, b, h.last(uid))
            await h.send(uid, "/menu")


async def test_cancel_by_mentor_blind_verification_and_resolution(tg):
    h = tg
    d = await onboard(h)
    await link_class_group(h, d["py"].id)
    await h.flush()
    async with h.app.read() as s:
        nxt = (await s.execute(select(Session).where(Session.class_id == d["py"].id, Session.status == "scheduled",
                                                     Session.start_at > utcnow()).order_by(Session.start_at))).scalars().first()
    # the mentor opens the class card and cancels the next session on behalf of the student
    await h.send(MENTOR, "/menu")
    await h.press(MENTOR, "m:cls")
    await h.press(MENTOR, f"cl:{d['py'].id}")
    await h.press(MENTOR, f"f:cancel:c={d['py'].id}")
    await h.press(MENTOR, f"wz:p:{nxt.id}")
    await h.press(MENTOR, "wz:p:student")
    await h.press(MENTOR, "wz:p:بیماری")
    await h.press(MENTOR, "wz:p:later")
    assert "بازبینی نهایی" in h.last(MENTOR)
    await h.press(MENTOR, "wz:ok:ok")
    assert "لغو جلسه ثبت شد" in h.last(MENTOR), h.last(MENTOR)
    await h.flush()
    # the class group gets a public notice; staff get a notice that does not reveal the claimed origin
    assert any("برگزار نمی‌شود" in t for t in h.texts(GROUP))
    teacher_texts = h.all_text(TEACHER)
    assert "صحت‌سنجی محرمانه" in teacher_texts
    assert "در حال صحت‌سنجی" in teacher_texts
    # teacher and head answer blindly from their own chats
    async with h.app.read() as s:
        inc = (await s.execute(select(Incident).where(Incident.session_id == nxt.id))).scalar_one()
        vs = {v.verifier_id: v for v in (await s.execute(select(Verification).where(Verification.incident_id == inc.id))).scalars()}
    assert vs[d["mentor"].id].is_reporter and vs[d["mentor"].id].answer == "student"
    await h.press(TEACHER, f"vf:{vs[d['teacher'].id].id}:teacher")
    assert "پاسخ شما ثبت شد" in h.last(TEACHER)
    await h.press(HEAD, f"vf:{vs[d['head'].id].id}:student")
    await h.flush()
    async with h.app.read() as s:
        inc = await s.get(Incident, inc.id)
        assert inc.status == "disputed", inc.status
    # a mismatch asks the minority for an explanation and lets managers decide
    assert "درخواست توضیح" in h.all_text(TEACHER)
    ex_btn = next(b for b in h.buttons(TEACHER) if b.startswith("ex:"))
    await h.press(TEACHER, ex_btn)
    await h.send(TEACHER, "دانشجو ساعت ۴ پیام داد که نمی‌آید، من فکر کردم خودم لغو کردم")
    await h.press(TEACHER, "wz:ok:ok")
    assert "پاسخ شما ثبت" in h.last(TEACHER)
    await h.send(ADMIN, "/menu")
    await h.press(ADMIN, "rp:in:open")
    await h.press(ADMIN, f"in:{inc.id}")
    assert "صحت‌سنجی" in h.last(ADMIN) and "مدرس" in h.last(ADMIN)
    await h.press(ADMIN, f"rs:{inc.id}:student")
    await h.press(ADMIN, "wz:sk")
    await h.press(ADMIN, "wz:ok:ok")
    async with h.app.read() as s:
        inc = await s.get(Incident, inc.id)
        sess = await s.get(Session, nxt.id)
        assert inc.status == "resolved" and sess.cancel_origin_verified == "student"
    # the whole story, origin to outcome, is one chain
    await h.press(ADMIN, f"in:{inc.id}")
    await h.press(ADMIN, f"ich:{inc.chain_id}")
    chain = h.last(ADMIN)
    for label in ("جلسه لغو شد", "درخواست صحت‌سنجی", "مغایرت", "پاسخ درخواست توضیح", "پرونده رسیدگی شد"):
        assert label in chain, (label, chain)
    # a mentor cannot see the answers of others
    await h.press(MENTOR, "m:home") if "m:home" in h.buttons(MENTOR) else await h.send(MENTOR, "/menu")
    async with h.app.read() as s:
        ev = (await s.execute(select(Event).where(Event.type == "verification.answered"))).scalars().first()
    from bot.tg import screens
    async with h.app.read() as s:
        mentor = await s.get(User, d["mentor"].id)
    text, _ = await screens.chain_screen(h.app, mentor, ev.chain_id)
    assert "لغو از طرف مدرس" not in text


async def test_teacher_day_scheduler_attendance_and_mentor_follow_up(tg):
    h = tg
    d = await onboard(h)
    await link_class_group(h, d["py"].id)
    # move the next session of the class to "now + 20 minutes" so the reminders fire
    async with h.app.sessionmaker() as s:
        x = (await s.execute(select(Session).where(Session.class_id == d["py"].id, Session.status == "scheduled",
                                                   Session.start_at > utcnow()).order_by(Session.start_at))).scalars().first()
        x.start_at = utcnow() + timedelta(minutes=20)
        await s.commit()
        sid = x.id
    sch = Scheduler(h.app)
    await sch.tick()
    await h.flush()
    assert "یادآوری جلسه" in h.all_text(TEACHER)
    # the mentor reports in advance that Sara will be late
    await h.press(MENTOR, f"f:prenotify:s={sid}")
    async with h.app.read() as s:
        enrs = {st.full_name: e for e, st in (await s.execute(
            select(Enrollment, Student).join(Student, Student.id == Enrollment.student_id))).all()}
    sara = f"wz:p:{enrs['سارا محمدی'].id}.g"
    await h.press(MENTOR, sara)
    await h.press(MENTOR, "wz:p:late")
    await h.press(MENTOR, "wz:p:15")
    await h.press(MENTOR, "wz:sk")
    await h.press(MENTOR, "wz:ok:ok")
    assert "اطلاع ثبت شد" in h.last(MENTOR), h.last(MENTOR)
    # 7 minutes after start nobody reported: the teacher is asked
    await sch.tick(now=utcnow() + timedelta(minutes=27))
    await h.flush()
    assert "کلاس شروع شد؟" in h.all_text(TEACHER)
    await h.press(TEACHER, f"ss:{sid}:start")
    async with h.app.read() as s:
        x = await s.get(Session, sid)
        assert x.status == "started" and (x.teacher_late_min or 0) == 0
    # after class: attendance with Ali absent (not notified) and Sara late (notified)
    await h.press(TEACHER, f"f:held:s={sid}")
    async with h.app.read() as s:
        ali = (await s.execute(select(Student).where(Student.full_name == "علی رضایی"))).scalar_one()
    await h.press(TEACHER, f"wz:a:{ali.id}")
    await h.press(TEACHER, "wz:ad")
    await h.press(TEACHER, "wz:sk")
    await h.press(TEACHER, "wz:ok:ok")
    assert "حضور و غیاب ثبت شد" in h.last(TEACHER), h.last(TEACHER)
    await h.flush()
    # the mentor is asked whether they knew about Ali's absence
    assert "غیبت" in h.all_text(MENTOR)
    ab = next(b for b in h.buttons(MENTOR) if b.startswith("ab:") and b.endswith(":followed"))
    await h.press(MENTOR, ab)
    async with h.app.read() as s:
        att = (await s.execute(select(Attendance).where(Attendance.session_id == sid, Attendance.student_id == ali.id))).scalar_one()
        assert att.status == "absent" and att.mentor_ack == "followed" and att.notified is False
        inc = (await s.execute(select(Incident).where(Incident.kind == "unnotified_absence"))).scalar_one()
        assert inc.student_id == ali.id
    # reports: unnotified absences and the dashboard
    await h.send(ADMIN, "/menu")
    await h.press(ADMIN, "rp")
    assert "داشبورد" in h.last(ADMIN)
    await h.press(ADMIN, "rp:ab:7d:u")
    assert "علی رضایی" in h.last(ADMIN)
    await h.press(ADMIN, "rp:ov:7d")
    await h.press(ADMIN, "rp:x:7d")
    assert h.session.documents and h.session.documents[-1]["chat_id"] == ADMIN
    # content after class (no model needed: the teacher's own text is posted with attachments)
    h.app.llm = None
    await h.send(TEACHER, "/menu")
    await h.press(TEACHER, "ct:new")
    await h.press(TEACHER, f"ct:c{d['py'].id}")
    await h.press(TEACHER, f"ct:{sid}")
    await h.press(TEACHER, "cn:k:lesson")
    await h.send(TEACHER, "امروز حلقه for و range را یاد گرفتیم.")
    await h.send_document(TEACHER, "loops.py", b"for i in range(3):\n    print(i)\n")
    await h.press(TEACHER, "cn:f")
    await h.press(TEACHER, "cn:send")
    async with h.app.read() as s:
        post = (await s.execute(select(ContentPost))).scalar_one()
        assert post.session_id == sid and "loops.py" in post.files
    assert any("حلقه for" in t for t in h.texts(GROUP))
    assert h.session.copies, "the code file is attached to the group post"


async def test_not_reported_session_goes_to_verification(tg):
    h = tg
    d = await onboard(h)
    async with h.app.sessionmaker() as s:
        x = (await s.execute(select(Session).where(Session.class_id == d["ai"].id).order_by(Session.start_at))).scalars().first()
        x.start_at = utcnow() - timedelta(hours=4)
        await s.commit()
        sid = x.id
    await Scheduler(h.app).tick()
    await h.flush()
    async with h.app.read() as s:
        x = await s.get(Session, sid)
        inc = (await s.execute(select(Incident).where(Incident.session_id == sid, Incident.kind == "not_reported"))).scalar_one()
        assert x.not_reported and inc.status == "verifying"
    assert "گزارش این جلسه ثبت نشده" in h.all_text(TEACHER)
    assert "صحت‌سنجی محرمانه" in h.all_text(MENTOR)
    # the teacher answers late: "not held, the student did not come" -> private class cancelled by the student
    await h.press(TEACHER, f"ss:{sid}:cancel")
    await h.press(TEACHER, "wz:p:student")
    await h.press(TEACHER, "wz:sk")
    await h.press(TEACHER, "wz:p:end")
    await h.press(TEACHER, "wz:ok:ok")
    async with h.app.read() as s:
        x = await s.get(Session, sid)
        assert x.status == "cancelled"
        mk = (await s.execute(select(Session).where(Session.makeup_for_id == sid))).scalar_one()
        assert mk.kind == "makeup"


async def test_assistant_opens_prefilled_form(tg):
    h = tg
    d = await onboard(h)
    async with h.app.read() as s:
        nxt = (await s.execute(select(Session).where(Session.class_id == d["py"].id, Session.status == "scheduled",
                                                     Session.start_at > utcnow()).order_by(Session.start_at))).scalars().first()
    day = local_now().date() + timedelta(days=(nxt.start_at.date() - utcnow().date()).days)
    from bot.ui.fa import jdate
    h.app.llm.responses["Pick exactly ONE intent"] = {
        "intent": "student_absence", "slots": {"student": "علی", "date": jdate(day, with_weekday=False)},
        "reply": "اطلاع غیبت علی رضایی برای جلسه بعد", "confidence": 0.9}
    await h.send(MENTOR, f"علی رضایی {jdate(day, with_weekday=False)} نمیتونه بیاد سر کلاس")
    texts = h.all_text(MENTOR)
    assert "اطلاع غیبت علی رضایی" in texts
    last = h.last(MENTOR)
    assert "علی رضایی" in last and "پایتون" in last, last
    # only "absent/late" was missing in the slots? no: kind is set, so the next question is the optional note
    assert "توضیح" in last or "بازبینی نهایی" in last, last
    if "wz:sk" in h.buttons(MENTOR):
        await h.press(MENTOR, "wz:sk")
    await h.press(MENTOR, "wz:ok:ok")
    async with h.app.read() as s:
        ali = (await s.execute(select(Student).where(Student.full_name == "علی رضایی"))).scalar_one()
        att = (await s.execute(select(Attendance).where(Attendance.student_id == ali.id))).scalar_one()
        assert att.status == "excused" and att.notified is True
        assert (await s.execute(select(Event).where(Event.type == "assistant.request"))).scalars().first() is not None
    # without a model, a simple sentence still finds the form by keywords
    h.app.llm = None
    await h.send(TEACHER, "امروز ۱۵ دقیقه تاخیر دارم")
    assert "اعلام تأخیر" in h.all_text(TEACHER)


async def test_group_messages_from_staff_and_outsiders(tg):
    h = tg
    d = await onboard(h)
    await link_class_group(h, d["py"].id)
    await h.flush()
    assert any("اطلاعیه‌های کلاس" in t for t in h.texts(GROUP))
    h.app.llm.responses["written in a class Telegram group"] = {
        "kind": "absence", "student": "علی رضایی", "minutes": None, "when_text": "امروز",
        "summary": "مادر علی خبر داد امروز نمی‌آید", "needs_staff": True}
    await h.send(PARENT, "@academy_test_bot سلام، علی امروز مریضه نمیاد", chat_id=GROUP, name="مادر علی")
    assert "پیام شما به منتور رسید" in h.last(GROUP)
    await h.flush()
    mt = h.all_text(MENTOR)
    assert "اطلاع غیبت در گروه کلاس" in mt and "مادر علی" in mt
    assert any(b.startswith("f:prenotify:e=") for b in h.buttons(MENTOR))
    async with h.app.read() as s:
        ev = (await s.execute(select(Event).where(Event.type == "group.report"))).scalars().all()
        assert any(e.payload and e.payload.get("kind") == "absence" for e in ev)
    # plain chatter is ignored unless listening is on
    before = len(h.texts(MENTOR))
    await h.send(PARENT, "ممنون از کلاس خوب امروز", chat_id=GROUP, name="مادر علی")
    await h.flush()
    assert len(h.texts(MENTOR)) == before
    # staff writing to the bot inside the group continue in private
    h.app.llm.responses["Pick exactly ONE intent"] = {"intent": "show_today", "slots": {}, "reply": "برنامه امروز"}
    await h.send(TEACHER, "@academy_test_bot برنامه امروز چیه؟", chat_id=GROUP, name="Teacher")
    assert "در گفتگوی خصوصی ادامه" in h.last(GROUP)
    assert "برنامه امروز" in h.all_text(TEACHER)


async def test_permissions_are_enforced_on_crafted_buttons(tg):
    h = tg
    d = await onboard(h)
    async with h.app.read() as s:
        nxt = (await s.execute(select(Session).where(Session.class_id == d["py"].id).order_by(Session.start_at))).scalars().first()
    # a mentor cannot open management screens, even with a crafted callback
    h.session.messages[(MENTOR, 1)] = {"chat_id": MENTOR, "message_id": 1, "text": "x",
                                       "buttons": [["ad:people", "ad:set", "rp:ov:7d", f"ss:{nxt.id}:start"]]}
    h.session.order.append((MENTOR, 1))
    for data in ("ad:people", "ad:set", "rp:ov:7d"):
        await h.press(MENTOR, data)
        assert h.session.alerts[-1] == "دسترسی ندارید.", (data, h.session.alerts[-1:])
    await h.press(MENTOR, f"ss:{nxt.id}:start")
    assert "در دسترسی شما نیست" in h.session.alerts[-1]
    # unknown people get the sign-in message only
    await h.send(777, "سلام")
    assert "مخصوص کادر آکادمی" in h.last(777)
    async with h.app.read() as s:
        assert (await s.execute(select(Notification).where(Notification.status == "failed"))).scalars().first() is None


async def test_old_bot_channel_and_staff_are_brought_over(tg, tmp_path):
    import json

    from bot.db.models import Chat
    from bot.services import legacy
    h = tg
    old = tmp_path / "old_bot"
    old.mkdir()
    (old / "state.json").write_text(json.dumps({
        "sessions": {"777001": {"username": "ostad_karimi", "at": "x"}, str(ADMIN): {"username": "t2", "at": "x"},
                     "777002": {"username": "gone", "at": "x"}},
        "chats": {"-100777": {"chat_id": -100777, "class_code": "PY101", "status": "linked", "title": "PY101",
                              "type": "channel", "added_by": 1, "linked_by": 1}}}), encoding="utf-8")
    (old / "teachers.json").write_text(json.dumps({"teachers": {
        "ostad_karimi": {"name": "استاد کریمی", "role": "teacher", "salt": "s", "password_hash": "h", "classes": ["PY101"]},
        "t2": {"name": "مدرس دوم", "role": "teacher", "classes": []}}, "classes": {}}), encoding="utf-8")
    state, teachers = legacy.read_folder(old)
    async with h.app.unit(None, "import") as u:
        assert await legacy.import_old(u, state, teachers) == {"chats": 1, "chats_known": 0, "staff": 2, "staff_known": 0}
    async with h.app.unit(None, "import") as u:
        assert await legacy.import_old(u, state, teachers) == {"chats": 0, "chats_known": 1, "staff": 0, "staff_known": 2}

    # a teacher who used the old bot is recognised by Telegram, no invite needed
    await h.send(777001, "/start", name="Karimi")
    assert "استاد کریمی" in h.last(777001) and "مدرس" in h.last(777001)
    # ADMIN_IDS still makes the admin an admin, even though the old bot knew them as a teacher
    await h.send(ADMIN, "/start", name="Admin")
    assert "مدیر" in h.last(ADMIN) and "ad:cls" in h.buttons(ADMIN)
    # the old channel waits in the admin's to-do list until it gets a purpose
    await h.press(ADMIN, "m:tasks")
    gp = next(b for b in h.buttons(ADMIN) if b.startswith("gp:"))
    await h.press(ADMIN, gp)
    await h.press(ADMIN, f"gx:{gp[3:]}:announcements")
    async with h.app.read() as s:
        ch = (await s.execute(select(Chat).where(Chat.tg_chat_id == -100777))).scalar_one()
        assert ch.purpose == "announcements" and ch.status == "linked"


async def test_demo_academy_and_role_switching(tmp_path):
    from bot.services import demo
    s = Settings(database_url=f"sqlite+aiosqlite:///{tmp_path / 'demo.db'}", data_dir=tmp_path, scheduler_enabled=False,
                 admin_ids=frozenset({ADMIN}), demo_mode=True)
    app = App(s, llm=FakeLLM())
    await app.init()
    try:
        st = await demo.seed(app)
        assert st["classes"] == 8 and st["held"] > 20 and st["cancelled"] == 2
        h = Harness(app, fresh_dispatcher(app))
        await h.send(ADMIN, "/start", name="Sina")
        await h.send(ADMIN, "/demo")
        teacher = next(p for p in await demo.staff(app) if p.full_name == "استاد احمدی")
        await h.press(ADMIN, f"dm:{teacher.id}")
        assert "جای استاد احمدی" in h.last(ADMIN) and "مدرس" in h.last(ADMIN)
        await h.press(ADMIN, "m:tasks")
        assert "درخواست توضیح" in h.last(ADMIN) or any(b.startswith("ex:") for b in h.buttons(ADMIN))
        # back to the admin account
        await h.send(ADMIN, "/demo")
        me = next(p for p in await demo.staff(app) if "admin" in (p.roles or []))
        await h.press(ADMIN, f"dm:{me.id}")
        assert "ad:cls" in h.buttons(ADMIN)
        # the head mentor sees the disputed cancellation waiting for a decision
        head = next(p for p in await demo.staff(app) if p.full_name == "رضا سرگروه")
        await h.send(ADMIN, "/demo")
        await h.press(ADMIN, f"dm:{head.id}")
        await h.press(ADMIN, "m:tasks")
        assert any(b.startswith("in:") for b in h.buttons(ADMIN)) or "پرونده" in h.last(ADMIN)
        # someone who is not in ADMIN_IDS is told why, with their own id
        await h.send(777000111, "/demo", name="Guest")
        assert "777000111" in h.last(777000111) and "ADMIN_IDS" in h.last(777000111)
    finally:
        await app.close()


async def test_demo_command_is_off_outside_demo_mode(tg):
    await tg.send(ADMIN, "/start", name="Admin")
    await tg.send(ADMIN, "/demo")
    assert "حالت عادی" in tg.last(ADMIN)


async def test_admin_of_main_database_gets_into_the_demo(tmp_path):
    """The owner became admin through an invite link (not ADMIN_IDS); the demo must still know them."""
    from bot.services import demo, users
    main = App(Settings(database_url=f"sqlite+aiosqlite:///{tmp_path / 'academy.db'}", data_dir=tmp_path,
                        scheduler_enabled=False), llm=FakeLLM())
    await main.init()
    try:
        async with main.unit(None, "test") as u:
            boss = await users.create_user(u, "Sina", ["admin"])
            boss.tg_id = 5550001
            await users.create_user(u, "Some Mentor", ["mentor"])
    finally:
        await main.close()
    d = tmp_path / "demo"
    d.mkdir()
    app = App(Settings(database_url=f"sqlite+aiosqlite:///{d / 'academy.db'}", data_dir=d, scheduler_enabled=False,
                       admin_ids=frozenset({999}), demo_mode=True), llm=FakeLLM())
    await app.init()
    try:
        assert demo.admins_of_main_db(app) == [5550001]
        demo.add_operators(app, demo.admins_of_main_db(app))
        await demo.seed(app)
        h = Harness(app, fresh_dispatcher(app))
        await h.send(5550001, "/start", name="Sina")
        assert "لینک دعوت" not in h.last(5550001)
        await h.send(5550001, "/demo")
        teacher = next(p for p in await demo.staff(app) if p.full_name == "استاد احمدی")
        await h.press(5550001, f"dm:{teacher.id}")
        assert "جای استاد احمدی" in h.last(5550001)
        await h.send(5550001, "/demo")  # still allowed while acting as the teacher
        assert any(b.startswith("dm:") for b in h.buttons(5550001))
    finally:
        await app.close()


SINA_CHECK = ("الان یکی از کلاس ها کنسل شده . میخوام منتور تاییدش کنه که دانشجو گفته . چک کنم ببینم استاد کم کاری "
              "کرده یا دانشجو واقعا")


async def test_checking_an_old_cancellation_asks_the_mentor_again(tmp_path):
    """«a class was cancelled, I want the mentor to confirm» must open the case, not a new cancellation form."""
    from bot.db.models import Incident, Verification
    from bot.services import demo
    from sqlalchemy import select
    app = App(Settings(database_url=f"sqlite+aiosqlite:///{tmp_path / 'd.db'}", data_dir=tmp_path, scheduler_enabled=False,
                       admin_ids=frozenset({ADMIN}), demo_mode=True), llm=FakeLLM())
    await app.init()
    try:
        await demo.seed(app)
        h = Harness(app, fresh_dispatcher(app))
        await h.send(ADMIN, "/start", name="Sina")
        await h.send(ADMIN, SINA_CHECK)
        assert "مرحله" not in h.last(ADMIN)  # no cancel form was opened
        assert "کدام لغو" in h.last(ADMIN)
        async with app.read() as s:
            inc = (await s.execute(select(Incident).where(Incident.kind == "cancellation", Incident.status == "confirmed")
                                   )).scalars().first()
        await h.press(ADMIN, f"in:{inc.id}")
        await h.press(ADMIN, f"rv:{inc.id}")
        assert "دوباره بپرس" in h.last(ADMIN)
        mentor = next(p for p in await demo.staff(app) if p.full_name == "علی منتور")
        await h.press(ADMIN, f"rv:{inc.id}:{mentor.id}")
        assert "فرستاده شد" in h.last(ADMIN)
        async with app.read() as s:
            assert (await s.get(Incident, inc.id)).status == "verifying"
            v = (await s.execute(select(Verification).where(Verification.incident_id == inc.id,
                                                            Verification.status == "pending"))).scalars().one()
        # the mentor answers (acting as the mentor in the demo); the newest answer is what counts
        await h.send(ADMIN, "/demo")
        await h.press(ADMIN, f"dm:{mentor.id}")
        await h.press(ADMIN, "m:tasks")
        await h.press(ADMIN, f"vq:{v.id}")
        await h.press(ADMIN, f"vf:{v.id}:teacher")
        async with app.read() as s:
            assert (await s.get(Incident, inc.id)).status == "disputed"
    finally:
        await app.close()


async def test_commands_work_in_the_middle_of_a_form(tg):
    await tg.send(ADMIN, "/start", name="Admin")
    await tg.press(ADMIN, "f:announce")
    assert "مرحله" in tg.last(ADMIN)
    await tg.send(ADMIN, "/menu")
    assert "f:announce" in tg.buttons(ADMIN)  # the main menu came back
    await tg.press(ADMIN, "f:announce")
    await tg.send(ADMIN, "/cancel")
    assert any("لغو شد" in t for t in tg.texts(ADMIN)[-3:])

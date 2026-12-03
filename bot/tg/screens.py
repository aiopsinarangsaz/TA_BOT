"""Read-only screens: home menu, my tasks, today, classes, sessions, students, people, cases, personas."""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from ..db.models import (Attendance, ChangeRequest, Chat, Enrollment, Event, Explanation, Incident, Klass,
                         Persona, Session, Student, Team, User, Verification)
from ..services import access, audience, classes, personas, reports
from ..services.catalog import (ADMIN, ATT_ICON, ATT_LABEL, CATEGORY_LABEL, DEPUTY, EVENTS, HEAD,
                                MENTOR, ORIGIN_LABEL, ROLE_LABEL, SESSION_STATUS_ICON, TEACHER,
                                roles_label)
from ..ui import cards
from ..ui.fa import (esc, fa_num, hm, jdate, jdt, local_now, minutes_fa, pct, utcnow)
from .kb import Rows
from .options import class_label, session_btn

Screen = tuple[str, Rows]
BACK_HOME = [("🏠 منوی اصلی", "m:home")]


# ------------------------------------------------------------------ home
async def pending(s, me: User) -> list[tuple[str, str]]:
    items: list[tuple[str, str]] = []
    vs = (await s.execute(select(Verification).where(Verification.verifier_id == me.id,
                                                     Verification.status == "pending"))).scalars().all()
    for v in vs:
        inc = await s.get(Incident, v.incident_id)
        items.append((f"🔎 صحت‌سنجی: {inc.title}"[:60], f"vq:{v.id}"))
    exs = (await s.execute(select(Explanation).where(Explanation.target_id == me.id, Explanation.status == "open"))).scalars().all()
    for e in exs:
        asker = await s.get(User, e.requester_id) if e.requester_id else None
        about = f" ({asker.full_name})" if asker else ""
        items.append((f"📝 توضیح بدهید{about}: {e.question or ''}"[:60], f"ex:{e.id}"))
    rqs = (await s.execute(select(ChangeRequest).where(ChangeRequest.approver_id == me.id,
                                                       ChangeRequest.status == "pending"))).scalars().all()
    for r in rqs:
        k = await s.get(Klass, r.class_id)
        items.append((f"📮 درخواست {'جابجایی' if r.kind == 'reschedule' else 'جبرانی'}: {k.title}"[:60], f"rqv:{r.id}"))
    if me.has(MENTOR, HEAD):
        q = (select(Attendance, Student).join(Student, Student.id == Attendance.student_id)
             .join(Session, Session.id == Attendance.session_id)
             .join(Enrollment, (Enrollment.student_id == Attendance.student_id) & (Enrollment.class_id == Session.class_id))
             .where(Enrollment.mentor_id == me.id, Attendance.status == "absent", Attendance.notified.is_(False),
                    Attendance.mentor_ack.is_(None)))
        for a, st in (await s.execute(q)).all():
            items.append((f"🚷 غیبت بدون اطلاع: {st.full_name}"[:60], f"abv:{a.id}"))
    if me.has(TEACHER):
        now = utcnow()
        q = select(Session).where(Session.teacher_id == me.id, Session.status.in_(("scheduled", "started")),
                                  Session.start_at < now - timedelta(minutes=60), Session.start_at > now - timedelta(days=14))
        for x in (await s.execute(q.order_by(Session.start_at))).scalars().all():
            if x.start_at + timedelta(minutes=x.duration_min) < now:
                k = await s.get(Klass, x.class_id)
                items.append((f"🕳 گزارش نشده: {k.title} ج{fa_num(x.seq or '')}"[:60], f"se:{x.id}"))
    if access.can(me, "chats.manage"):
        for c in (await s.execute(select(Chat).where(Chat.status == "pending").order_by(Chat.id).limit(10))).scalars():
            items.append((f"🔗 تعیین کاربرد: {c.title}"[:60], f"gp:{c.id}"))
    if access.can(me, "incident.resolve"):
        ids = await access.visible_class_ids(s, me)
        q = select(Incident).where(Incident.status.in_(("disputed", "unverified")))
        if ids is not None:
            q = q.where(Incident.class_id.in_(ids or {-1}))
        for inc in (await s.execute(q.order_by(Incident.id.desc()).limit(15))).scalars().all():
            items.append((f"⚖️ پرونده #{fa_num(inc.id)}: {inc.title}"[:60], f"in:{inc.id}"))
    return items


def menu_rows(me: User, n_tasks: int) -> Rows:
    rows: Rows = [[(f"📥 کارهای منتظر من ({fa_num(n_tasks)})" if n_tasks else "📥 کارهای منتظر من", "m:tasks")],
                  [("🗓 برنامه امروز", "m:today"), ("📚 کلاس‌ها", "m:cls")]]
    rows.append([("📝 ثبت رویداد جلسه", "m:ev"), ("✉️ پیام و هماهنگی", "m:msg")])
    if me.has(TEACHER):
        rows.append([("📚 ثبت محتوای جلسه", "ct:new")])
    if me.has(MENTOR, HEAD):
        rows.append([("🎓 دانشجوهای من", "m:stu")])
    if me.has(HEAD) and not me.has(ADMIN, DEPUTY):
        rows.append([("🤝 تیم من", "m:team"), ("📊 گزارش‌ها", "rp")])
    if me.has(ADMIN, DEPUTY):
        rows.append([("📊 داشبورد و گزارش‌ها", "rp"), ("⚖️ پرونده‌ها", "rp:in:open")])
        rows.append([("🏫 مدیریت کلاس‌ها", "ad:cls"), ("👤 کادر و تیم‌ها", "ad:people")])
        rows.append([("📣 اطلاعیه", "f:announce"), ("🔗 گروه‌ها و کانال‌ها", "ad:chats")])
        if me.has(ADMIN):
            rows.append([("⚙️ تنظیمات و وضعیت سیستم", "ad:set")])
    elif me.has(HEAD):
        rows.append([("⚖️ پرونده‌ها", "rp:in:open"), ("📣 اطلاعیه", "f:announce")])
    rows.append([("❓ راهنما", "m:help")])
    return rows


async def home(app, me: User) -> Screen:
    async with app.read() as s:
        items = await pending(s, me)
        today = await today_sessions(s, me)
        empty = access.is_manager(me) and (await s.execute(select(Klass.id).limit(1))).first() is None
    lines = [f"👋 سلام <b>{esc(me.full_name)}</b>", f"<i>{roles_label(me.roles)}</i>", ""]
    if empty:
        lines.append("\n🚀 <b>شروع کار</b>: هنوز کلاسی ثبت نشده.\n"
                     "۱. «🏫 مدیریت کلاس‌ها» ← «📥 ورود کلاس‌ها»: فایل CSV یا Excel کلاس‌ها را بفرستید.\n"
                     "۲. «👤 کادر و تیم‌ها»: معاون، سرگروه‌ها و تیم منتورها را اضافه کنید.\n"
                     "۳. ربات را به گروه‌ها و کانال اضافه کنید و کاربرد هر کدام را انتخاب کنید.")
    if today:
        lines.append(f"🗓 امروز <b>{fa_num(len(today))}</b> جلسه دارید.")
    if items:
        lines.append(f"📥 <b>{fa_num(len(items))}</b> کار منتظر شماست.")
    if not today and not items and not empty:
        lines.append("☕️ امروز جلسه یا کار منتظری ندارید.")
    lines.append("")
    lines.append("💬 لازم نیست دنبال دکمه بگردید. بنویسید یا ویس بفرستید چه می‌خواهید، مثلاً:\n"
                 "<i>«جلسه فردای پایتون کنسله، دانشجو مریضه»</i>")
    return "\n".join(lines), menu_rows(me, len(items))


async def tasks_screen(app, me: User) -> Screen:
    async with app.read() as s:
        items = await pending(s, me)
    if not items:
        return "📥 <b>کارهای منتظر من</b>\n\nکاری منتظر شما نیست. 🌿", [BACK_HOME]
    rows = [[(t, d)] for t, d in items[:25]]
    rows.append(BACK_HOME)
    return f"📥 <b>کارهای منتظر من</b> ({fa_num(len(items))})\nبرای انجام هر کار، روی آن بزنید:", rows


def events_menu(me: User) -> Screen:
    rows: Rows = []
    if me.has(TEACHER):
        rows += [[("▶️ شروع کلاس", "f:start"), ("⏳ اعلام تأخیر", "f:delay")],
                 [("✅ برگزار شد + حضور و غیاب", "f:held")]]
    rows.append([("❌ لغو جلسه", "f:cancel"), ("🔀 جابجایی جلسه", "f:resched")])
    rows.append([("🔁 جلسه جبرانی", "f:makeup")])
    if me.has(MENTOR, HEAD, ADMIN, DEPUTY):
        rows.append([("📨 اطلاع غیبت/تأخیر دانشجو", "f:prenotify")])
    if me.has(TEACHER, ADMIN, DEPUTY):
        rows.append([("⏱ ثبت تأخیر مدرس", "f:tlate"), ("➕ جلسه اضافه", "f:extra")])
    if me.has(ADMIN, DEPUTY):
        rows.append([("🏖 تعطیلی (لغو همه جلسات یک روز)", "f:holiday")])
    rows.append(BACK_HOME)
    return "📝 <b>ثبت رویداد جلسه</b>\nچه اتفاقی را ثبت می‌کنید؟", rows


def messages_menu(me: User) -> Screen:
    rows: Rows = [[("✉️ پیام به مدرس/منتور/همکار", "f:msg")], [("📝 درخواست توضیح", "f:askexp")]]
    if access.can(me, "announce.class") or access.can(me, "announce.team"):
        rows.append([("📣 اطلاعیه به گروه‌ها", "f:announce")])
    rows.append(BACK_HOME)
    return ("✉️ <b>پیام و هماهنگی</b>\nپیام شما قبل از ارسال مرتب می‌شود و نکات مهمش (مثل غیبت یا جابجایی) "
            "به‌صورت دکمه پیشنهاد می‌شود.", rows)


HELP = """❓ <b>راهنمای سریع</b>

<b>کارهای منتظر من</b>: هرچه از شما خواسته شده (صحت‌سنجی، توضیح، تأیید جابجایی، پیگیری غیبت) اینجاست.
<b>برنامه امروز</b>: جلسات امروز؛ روی هر جلسه بزنید تا کارهایش را ببینید.
<b>ثبت رویداد جلسه</b>: لغو، تأخیر، شروع، حضور و غیاب، جابجایی، جبرانی، اطلاع غیبت دانشجو.
<b>پیام و هماهنگی</b>: پیام به مدرس/منتور/سرگروه با مرتب‌سازی خودکار، درخواست توضیح، اطلاعیه.
<b>کلاس‌ها</b>: کارت هر کلاس، جلسات، دانشجوها، تاریخچه و پرسونا.

💬 <b>راه ساده‌تر</b>: هر وقت نمی‌دانید کدام دکمه، فقط بنویسید یا ویس بفرستید چه می‌خواهید؛
ربات فرم درست را با اطلاعات پرشده باز می‌کند و قبل از ثبت، همه‌چیز را به شما نشان می‌دهد.

/menu منوی اصلی · /cancel لغو فرم جاری"""

MENU_MAP = """منوی اصلی: «📥 کارهای منتظر من»، «🗓 برنامه امروز»، «📚 کلاس‌ها»، «📝 ثبت رویداد جلسه» (▶️ شروع کلاس، ⏳ اعلام تأخیر، ✅ برگزار شد + حضور و غیاب، ❌ لغو جلسه، 🔀 جابجایی جلسه، 🔁 جلسه جبرانی، 📨 اطلاع غیبت/تأخیر دانشجو، ⏱ ثبت تأخیر مدرس، ➕ جلسه اضافه، 🏖 تعطیلی)، «✉️ پیام و هماهنگی» (پیام به همکار، 📝 درخواست توضیح، 📣 اطلاعیه)، «📚 ثبت محتوای جلسه» (مدرس)، «🎓 دانشجوهای من» (منتور)، «📊 داشبورد و گزارش‌ها» و «⚖️ پرونده‌ها» (مدیر، معاون، سرگروه)، «🏫 مدیریت کلاس‌ها» (ورود CSV/اکسل، کلاس جدید، ویرایش، تغییر مدرس، ثبت‌نام، منتور کلاس)، «👤 کادر و تیم‌ها» (افزودن عضو و لینک دعوت، نقش‌ها، تیم‌ها)، «🔗 گروه‌ها و کانال‌ها» (ربات را به گروه اضافه کنید و در پیوی کاربرد گروه را انتخاب کنید)، «⚙️ تنظیمات». در هر کارت کلاس/دانشجو/جلسه دکمه‌های همان کار هست. صحت‌سنجی لغوها خودکار از مدرس، منتور و سرگروه پرسیده می‌شود."""


# ------------------------------------------------------------------ today / classes
async def today_sessions(s, me: User) -> list[Session]:
    now = local_now()
    from ..ui.fa import local_combine
    from datetime import time
    start = local_combine(now.date(), time(0, 0))
    q = select(Session).where(Session.start_at >= start, Session.start_at < start + timedelta(days=1))
    ids = await access.visible_class_ids(s, me)
    if ids is not None:
        q = q.where(Session.class_id.in_(ids or {-1}))
    return list((await s.execute(q.order_by(Session.start_at))).scalars().all())


async def today_screen(app, me: User) -> Screen:
    async with app.read() as s:
        ss = await today_sessions(s, me)
        rows: Rows = []
        lines = [f"🗓 <b>برنامه امروز</b> — {jdate(local_now().date())}"]
        if not ss:
            lines.append("\nامروز جلسه‌ای در حوزه شما نیست.")
        for x in ss[:30]:
            k = await s.get(Klass, x.class_id)
            t = await s.get(User, x.teacher_id) if x.teacher_id else None
            extra = ""
            if x.announced_delay_min and x.status == "scheduled":
                extra = f" · ⏳{fa_num(x.announced_delay_min)}′"
            lines.append(f"{SESSION_STATUS_ICON.get(x.status, '')} {hm(x.start_at)} · {esc(k.title)} ج{fa_num(x.seq or '–')} · {cards.name(t)}{extra}")
            rows.append([(f"{session_btn(x)} · {k.title}"[:60], f"se:{x.id}")])
    rows.append(BACK_HOME)
    return "\n".join(lines), rows


CLS_FILTERS = [("همه", "all"), ("👤 خصوصی", "private"), ("👥 نیمه", "semi"), ("🏫 گروهی", "group"), ("🎓 تمام‌شده", "done")]


async def classes_screen(app, me: User, flt: str = "all", page: int = 0) -> Screen:
    async with app.read() as s:
        ks = await access.visible_classes(s, me, include_finished=True)
    if flt == "done":
        ks = [k for k in ks if k.status in ("finished", "cancelled")]
    else:
        ks = [k for k in ks if k.status in ("planned", "active")]
        if flt != "all":
            ks = [k for k in ks if k.category == flt]
    per = 10
    chunk = ks[page * per:(page + 1) * per]
    rows: Rows = [[(("• " if f == flt else "") + lbl, f"m:cls:{f}:0") for lbl, f in CLS_FILTERS[:3]],
                  [(("• " if f == flt else "") + lbl, f"m:cls:{f}:0") for lbl, f in CLS_FILTERS[3:]]]
    for k in chunk:
        rows.append([(class_label(k)[:60], f"cl:{k.id}")])
    nav = []
    if page > 0:
        nav.append(("▶️ قبلی", f"m:cls:{flt}:{page - 1}"))
    if (page + 1) * per < len(ks):
        nav.append(("بعدی ◀️", f"m:cls:{flt}:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append(BACK_HOME)
    txt = f"📚 <b>کلاس‌ها</b> ({fa_num(len(ks))})"
    if not ks:
        txt += "\n\nکلاسی در این دسته نیست."
    else:
        txt += "\nبرای جستجو کافی است نام کلاس را بنویسید."
    return txt, rows


async def class_screen(app, me: User, class_id: int) -> Screen:
    async with app.read() as s:
        if not await access.can_see_class(s, me, class_id):
            return "⛔️ به این کلاس دسترسی ندارید.", [BACK_HOME]
        k = await s.get(Klass, class_id)
        teacher = await audience.class_teacher(s, k.id)
        mentors = await audience.class_mentors(s, k.id)
        prog = await classes.progress(s, k)
        n = len(await audience.active_enrollments(s, k.id))
        p = (await s.execute(select(Persona).where(Persona.entity_type == "class", Persona.entity_id == k.id))).scalar_one_or_none()
        groups = await audience.chats(s, "class", class_id=k.id)
        can = {a: await access.can_act_on_class(s, me, k.id, a) for a in (
            "session.cancel", "session.reschedule", "session.makeup", "session.report", "session.late", "class.manage",
            "staff.teacher", "enroll", "staff.mentor", "reports", "announce.class", "content.post")}
    text = cards.class_card(k, teacher, mentors, prog, n)
    text += f"\n🔗 گروه کلاس: {'متصل ✅' if groups else 'متصل نیست ⚠️'}"
    if p and p.tags:
        text += "\n🏷 " + " · ".join(esc(t) for t in p.tags)
    rows: Rows = [[("🗓 جلسات", f"cs:{k.id}:0"), ("🎓 دانشجوها", f"cst:{k.id}")]]
    if can["session.report"]:
        rows.append([("▶️ شروع", f"f:start:c={k.id}"), ("⏳ تأخیر", f"f:delay:c={k.id}"), ("✅ حضور و غیاب", f"f:held:c={k.id}")])
    act = []
    if can["session.cancel"]:
        act.append(("❌ لغو جلسه", f"f:cancel:c={k.id}"))
    if can["session.reschedule"]:
        act.append(("🔀 جابجایی", f"f:resched:c={k.id}"))
    if can["session.makeup"] and prog["pending_makeups"]:
        act.append(("🔁 جبرانی", f"f:makeup:c={k.id}"))
    if act:
        rows.append(act)
    rows.append([("✉️ پیام درباره کلاس", f"f:msg:c={k.id}"), ("📜 تاریخچه", f"ch:{k.id}:0")])
    extra = [("🧠 پرسونا", f"pc:class:{k.id}")]
    if can["announce.class"] and groups:
        extra.append(("📣 اعلام در گروه", f"f:announce:t=class,c={k.id}"))
    if can["content.post"]:
        extra.append(("📚 محتوا", f"ct:c{k.id}"))
    rows.append(extra)
    if can["class.manage"]:
        rows.append([("✏️ ویرایش", f"f:editclass:c={k.id}"), ("🔄 تغییر مدرس", f"f:chteacher:c={k.id}"),
                     ("🧾 ثبت‌نام", f"f:enroll:c={k.id}")])
        rows.append([("🤝 منتور کلاس", f"f:classmentor:c={k.id}"), ("📊 گزارش کامل", f"rp:cl:{k.id}")])
    rows.append([("⬅️ کلاس‌ها", "m:cls"), *BACK_HOME])
    return text, rows


async def sessions_screen(app, me: User, class_id: int, page: int = 0) -> Screen:
    async with app.read() as s:
        k = await s.get(Klass, class_id)
        ss = await classes.sessions_of(s, class_id)
    now = utcnow()
    if page < 0:
        page = 0
    per = 12
    if page == 0 and len(ss) > per:
        idx = next((i for i, x in enumerate(ss) if x.start_at > now), len(ss))
        page = max(0, (idx - 3) // per)
    chunk = ss[page * per:(page + 1) * per]
    lines = [f"🗓 <b>جلسات {esc(k.title)}</b> ({fa_num(len(ss))})"]
    rows: Rows = []
    for x in chunk:
        lbl = session_btn(x)
        rows.append([(lbl[:60], f"se:{x.id}")])
    nav = []
    if page > 0:
        nav.append(("▶️ قبلی", f"cs:{class_id}:{page - 1}"))
    if (page + 1) * per < len(ss):
        nav.append(("بعدی ◀️", f"cs:{class_id}:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([("⬅️ کلاس", f"cl:{class_id}"), *BACK_HOME])
    lines.append("✅ برگزار · 🕒 برنامه · ▶️ در حال برگزاری · ❌ لغو")
    return "\n".join(lines), rows


async def session_screen(app, me: User, session_id: int) -> Screen:
    async with app.read() as s:
        x = await s.get(Session, session_id)
        if x is None or not await access.can_see_class(s, me, x.class_id):
            return "⛔️ دسترسی ندارید.", [BACK_HOME]
        k = await s.get(Klass, x.class_id)
        t = await s.get(User, x.teacher_id) if x.teacher_id else None
        atts = (await s.execute(select(Attendance, Student).join(Student, Student.id == Attendance.student_id)
                                .where(Attendance.session_id == x.id))).all()
        inc = (await s.execute(select(Incident).where(Incident.session_id == x.id).order_by(Incident.id.desc()))).scalars().first()
        mk = (await s.execute(select(Session).where(Session.makeup_for_id == x.id))).scalars().first()
        orig = await s.get(Session, x.makeup_for_id) if x.makeup_for_id else None
        can_report = await access.can_act_on_class(s, me, k.id, "session.report")
        can_cancel = await access.can_act_on_class(s, me, k.id, "session.cancel")
        can_res = await access.can_act_on_class(s, me, k.id, "session.reschedule")
        can_mk = await access.can_act_on_class(s, me, k.id, "session.makeup")
        can_pre = await access.can_act_on_class(s, me, k.id, "attendance.prenotify")
    lines = [cards.class_title(k), f"🗓 {cards.session_label(x)}", f"📌 {cards.session_status(x)}",
             f"👨‍🏫 {cards.name(t)} · ⏱ {fa_num(x.duration_min)} دقیقه"]
    if x.original_start_at:
        lines.append(f"🔀 زمان اولیه: {jdt(x.original_start_at)}")
    if orig:
        lines.append(f"🔁 جبرانیِ جلسه {jdt(orig.start_at)}")
    if x.announced_delay_min:
        lines.append(f"⏳ تأخیر اعلام‌شده: {minutes_fa(x.announced_delay_min)}")
    if x.actual_start_at:
        lines.append(f"▶️ شروع واقعی: {hm(x.actual_start_at)}" + (f" (تأخیر {minutes_fa(x.teacher_late_min)})" if x.teacher_late_min else ""))
    if x.status == "cancelled":
        if access.is_manager(me) or me.has(HEAD):
            lines.append(f"❌ منشأ اعلامی: {ORIGIN_LABEL.get(x.cancel_origin or '', '—')}"
                         + (f" · تأییدشده: <b>{ORIGIN_LABEL.get(x.cancel_origin_verified, '')}</b>" if x.cancel_origin_verified else ""))
        elif x.cancel_origin_verified:
            lines.append(f"❌ منشأ تأییدشده: {ORIGIN_LABEL.get(x.cancel_origin_verified, '')}")
        if x.cancel_reason:
            lines.append(f"📝 {esc(x.cancel_reason)}")
        lines.append(f"🔁 جبرانی: {jdt(mk.start_at) if mk else {'end': 'انتهای دوره', 'later': 'تعیین نشده', 'none': 'ندارد'}.get(x.makeup_plan or '', '—')}")
    if x.not_reported:
        lines.append("🕳 این جلسه به‌موقع گزارش نشده بود.")
    if atts:
        lines.append("")
        lines.append("👥 <b>حضور و غیاب</b>")
        for a, st in atts:
            extra = f" ({minutes_fa(a.late_min)})" if a.late_min else ""
            extra += " · با اطلاع قبلی" if a.notified else (" · بدون اطلاع" if a.notified is False and a.status != "present" else "")
            lines.append(f"{ATT_ICON.get(a.status, '')} {esc(st.full_name)}: {ATT_LABEL.get(a.status, a.status)}{extra}")
    rows: Rows = []
    if x.status in ("scheduled", "started"):
        r = []
        if can_report and x.status == "scheduled":
            r += [("▶️ شروع", f"ss:{x.id}:start"), ("⏳ تأخیر", f"f:delay:s={x.id}")]
        if can_report:
            r.append(("✅ برگزار شد", f"f:held:s={x.id}"))
        if r:
            rows.append(r)
        r = []
        if can_cancel:
            r.append(("❌ لغو", f"f:cancel:s={x.id}"))
        if can_res and x.status == "scheduled":
            r.append(("🔀 جابجایی", f"f:resched:s={x.id}"))
        if r:
            rows.append(r)
        if can_pre and x.status == "scheduled":
            rows.append([("📨 اطلاع غیبت دانشجو", f"f:prenotify:s={x.id}")])
    elif x.status == "held":
        r = []
        if can_report:
            r.append(("✏️ اصلاح حضور و غیاب", f"f:held:s={x.id}"))
            r.append(("📚 ثبت محتوا", f"ct:{x.id}"))
        if r:
            rows.append(r)
    elif x.status == "cancelled" and not mk and can_mk and x.makeup_plan != "none":
        rows.append([("🔁 تعیین جبرانی", f"f:makeup:s={x.id}")])
    if inc:
        rows.append([(f"📂 پرونده #{fa_num(inc.id)}", f"in:{inc.id}")])
    rows.append([("⬅️ جلسات", f"cs:{k.id}:0"), ("📚 کلاس", f"cl:{k.id}")])
    return "\n".join(lines), rows


async def students_screen(app, me: User, class_id: int) -> Screen:
    async with app.read() as s:
        k = await s.get(Klass, class_id)
        rows_e = await audience.active_enrollments(s, class_id)
        allowed = await access.visible_student_ids(s, me)
        mentors = {u.id: u for u in await audience.class_mentors(s, class_id)}
    lines = [f"🎓 <b>دانشجوهای {esc(k.title)}</b> ({fa_num(len(rows_e))})"]
    rows: Rows = []
    for e, st in rows_e:
        m = mentors.get(e.mentor_id)
        lines.append(f"• {esc(st.full_name)} · 🤝 {cards.name(m)} · {CATEGORY_LABEL.get(e.reg_type, '')}")
        if allowed is None or st.id in allowed:
            rows.append([(f"🎓 {st.full_name}"[:60], f"st:{st.id}")])
    if not rows_e:
        lines.append("\nهنوز دانشجویی ثبت نشده.")
    rows.append([("⬅️ کلاس", f"cl:{class_id}"), *BACK_HOME])
    return "\n".join(lines), rows


async def my_students_screen(app, me: User) -> Screen:
    async with app.read() as s:
        q = (select(Enrollment, Student, Klass).join(Student, Student.id == Enrollment.student_id)
             .join(Klass, Klass.id == Enrollment.class_id)
             .where(Enrollment.mentor_id == me.id, Enrollment.status == "active").order_by(Student.full_name))
        rows_e = (await s.execute(q)).all()
    rows: Rows = [[(f"🎓 {st.full_name} — {k.title}"[:60], f"st:{st.id}")] for e, st, k in rows_e[:40]]
    rows.append(BACK_HOME)
    txt = f"🎓 <b>دانشجوهای من</b> ({fa_num(len(rows_e))})"
    if not rows_e:
        txt += "\n\nدانشجویی به شما سپرده نشده."
    return txt, rows


def fmt_metrics(kind: str, m: dict) -> list[str]:
    if not m:
        return []
    L = []
    if kind == "student":
        L.append(f"📈 حضور: {pct(m.get('attendance_rate'))} از {fa_num(m.get('held_sessions', 0))} جلسه برگزارشده")
        L.append(f"❌ غیبت: {fa_num(m.get('absent', 0))} · 🟡 با اطلاع: {fa_num(m.get('excused', 0))} · "
                 f"⏰ تأخیر: {fa_num(m.get('late', 0))}")
        L.append(f"⚠️ غیبت بدون اطلاع: {fa_num(m.get('unnotified_absences', 0))} · لغو از طرف دانشجو: "
                 f"{fa_num(m.get('cancelled_by_student', 0))}")
    elif kind == "teacher":
        L.append(f"📈 جلسات: {fa_num(m.get('held', 0))} برگزار از {fa_num(m.get('sessions_due', 0))} · "
                 f"لغو: {fa_num(m.get('cancelled', 0))} (از طرف مدرس: {fa_num(m.get('cancelled_by_teacher', 0))})")
        L.append(f"⏱ جلسات با تأخیر: {fa_num(m.get('late_sessions', 0))} (اعلام‌شده: {fa_num(m.get('announced_late', 0))})"
                 f" · میانگین {fa_num(m.get('avg_late_min', 0))} دقیقه")
        L.append(f"🧾 گزارش‌دهی: {pct(m.get('report_rate'))} · گزارش‌نشده: {fa_num(m.get('not_reported', 0))}")
        L.append(f"🔎 صحت‌سنجی: پاسخ {fa_num(m.get('verif_answered', 0))} از {fa_num(m.get('verif_asked', 0))}"
                 + (f" · میانگین {fa_num(m.get('verif_avg_min'))} دقیقه" if m.get("verif_avg_min") is not None else ""))
    elif kind == "mentor":
        L.append(f"🎓 دانشجوهای فعال: {fa_num(m.get('students', 0))}")
        L.append(f"🔎 صحت‌سنجی: پاسخ {fa_num(m.get('verif_answered', 0))} از {fa_num(m.get('verif_asked', 0))} · "
                 f"بی‌پاسخ: {fa_num(m.get('verif_expired', 0))}"
                 + (f" · میانگین {fa_num(m.get('verif_avg_min'))} دقیقه" if m.get("verif_avg_min") is not None else ""))
        L.append(f"🎯 هم‌خوانی پاسخ‌ها با نتیجه نهایی: {pct(m.get('verif_match_rate'))}")
        L.append(f"🚷 غیبت بدون اطلاع دانشجوها: {fa_num(m.get('unnotified_absences', 0))} · بی‌خبر بوده: "
                 f"{fa_num(m.get('acks_unaware', 0))}")
        L.append(f"✉️ پیام‌ها: {fa_num(m.get('messages_sent', 0))} · توضیح: {fa_num(m.get('explanations_answered', 0))} از "
                 f"{fa_num(m.get('explanations_asked', 0))}")
    elif kind == "class":
        L.append(f"📈 پیشرفت: {fa_num(m.get('held', 0))} از {fa_num(m.get('total', 0))} · حضور: {pct(m.get('attendance_rate'))}")
        by = m.get("cancelled_by") or {}
        if by:
            L.append("❌ لغو: " + " · ".join(f"{ORIGIN_LABEL.get(o, o)} {fa_num(n)}" for o, n in by.items()))
        L.append(f"⏱ تأخیر مدرس: {fa_num(m.get('teacher_late', 0))} · تغییر کادر: {fa_num(m.get('staff_changes', 0))} · "
                 f"پرونده‌ها: {fa_num(m.get('incidents', 0))}")
    return L


async def student_screen(app, me: User, student_id: int) -> Screen:
    async with app.read() as s:
        allowed = await access.visible_student_ids(s, me)
        if allowed is not None and student_id not in allowed:
            return "⛔️ به پرونده این دانشجو دسترسی ندارید.", [BACK_HOME]
        st = await s.get(Student, student_id)
        ens = (await s.execute(select(Enrollment, Klass).join(Klass, Klass.id == Enrollment.class_id)
                               .where(Enrollment.student_id == student_id))).all()
        p = await personas.get(s, "student", student_id)
        await s.commit()
        mentors = {e.mentor_id: await s.get(User, e.mentor_id) for e, _ in ens if e.mentor_id}
    lines = [f"🎓 <b>{esc(st.full_name)}</b>"]
    if st.phone and (access.is_manager(me) or me.has(MENTOR, HEAD)):
        lines.append(f"📱 {fa_num(st.phone)}")
    if st.age_group:
        lines.append(f"👶 {esc(st.age_group)}")
    lines.append(cards.LINE)
    for e, k in ens:
        lines.append(f"{cards.class_line(k)} · {CATEGORY_LABEL.get(e.reg_type, '')} · 🤝 {cards.name(mentors.get(e.mentor_id))}"
                     + ("" if e.status == "active" else f" · ({e.status})"))
    lines.append(cards.LINE)
    lines += fmt_metrics("student", p.metrics)
    if p.tags:
        lines.append("🏷 " + " · ".join(esc(t) for t in p.tags))
    if p.notes:
        lines.append("🗒 <b>یادداشت‌ها</b>")
        for n in p.notes[-4:]:
            lines.append(f"• {esc(n['text'])}")
    if p.ai_summary:
        lines.append(f"🧠 {esc(p.ai_summary.get('summary', ''))}")
    rows: Rows = []
    active = [(e, k) for e, k in ens if e.status == "active"]
    if active and access.can(me, "attendance.prenotify"):
        e, k = active[0]
        rows.append([("📨 اطلاع غیبت/تأخیر", f"f:prenotify:e={e.id}.{k.category[0]}" if len(active) == 1 else "f:prenotify")])
    if active:
        e, k = active[0]
        rows.append([("✉️ پیام درباره دانشجو", f"f:msg:c={k.id},st={student_id}")])
    rows.append([("🗒 یادداشت", f"f:note:k=student,i={student_id}"), ("🧠 تحلیل هوشمند", f"pa:student:{student_id}")])
    rows.append([("📜 تاریخچه", f"sh:{student_id}")])
    if active and access.can(me, "staff.mentor"):
        e, k = active[0]
        rows.append([("🔄 تغییر منتور", f"f:chmentor:e={e.id}.{k.category[0]}")])
    rows.append(BACK_HOME)
    return "\n".join(lines), rows


# ------------------------------------------------------------------ people
async def user_screen(app, me: User, user_id: int) -> Screen:
    async with app.read() as s:
        u = await s.get(User, user_id)
        ids = await access.scoped_user_ids(s, me)
        if ids is not None and user_id not in ids:
            return "⛔️ دسترسی ندارید.", [BACK_HOME]
        team = await s.get(Team, u.team_id) if u.team_id else None
        lines = [cards.user_card(u, team.name if team else None)]
        for kind in ("teacher", "mentor"):
            if (kind == "teacher" and u.has(TEACHER)) or (kind == "mentor" and u.has(MENTOR, HEAD)):
                p = await personas.get(s, kind, u.id)
                lines.append(cards.LINE)
                lines.append(f"<b>{'👨‍🏫 به‌عنوان مدرس' if kind == 'teacher' else '🤝 به‌عنوان منتور'}</b>")
                lines += fmt_metrics(kind, p.metrics)
                if p.tags:
                    lines.append("🏷 " + " · ".join(esc(t) for t in p.tags))
        await s.commit()
    rows: Rows = []
    kind = "teacher" if u.has(TEACHER) else "mentor" if u.has(MENTOR, HEAD) else None
    r = [("✉️ پیام", f"f:msg:u={u.id}"), ("📝 درخواست توضیح", f"f:askexp:u={u.id}")]
    if u.id != me.id:
        rows.append(r)
    if kind and access.can(me, "reports"):
        rows.append([("🧠 تحلیل هوشمند", f"pa:{kind}:{u.id}"), ("📜 تاریخچه", f"uh:{u.id}")])
    if access.can(me, "users.manage"):
        rows.append([("🔗 لینک دعوت جدید", f"ad:inv:{u.id}"), ("🎭 نقش‌ها", f"ad:roles:{u.id}")])
        rows.append([("🤝 تیم", f"ad:team:{u.id}"), ("⛔️ غیرفعال" if u.active else "✅ فعال‌سازی", f"ad:act:{u.id}")])
    rows.append(BACK_HOME)
    return "\n".join(lines), rows


# ------------------------------------------------------------------ incidents / history
async def incident_screen(app, me: User, inc_id: int) -> Screen:
    from ..services.verification import answers_table, resolve_buttons
    async with app.read() as s:
        inc = await s.get(Incident, inc_id)
        if inc is None:
            return "پرونده پیدا نشد.", [BACK_HOME]
        if inc.class_id and not await access.can_see_class(s, me, inc.class_id):
            return "⛔️ دسترسی ندارید.", [BACK_HOME]
        vs = (await s.execute(select(Verification).where(Verification.incident_id == inc.id))).scalars().all()
        exs = (await s.execute(select(Explanation).where(Explanation.incident_id == inc.id))).scalars().all()
        can_see_answers = access.can(me, "incident.resolve")
        mine = [v for v in vs if v.verifier_id == me.id]
        table = ""
        if can_see_answers and vs:
            # answers stay hidden from decision makers who are themselves still to answer
            if any(v.status == "pending" for v in mine):
                table = "🔒 شما هم در این صحت‌سنجی پرسیده شده‌اید؛ پاسخ دیگران بعد از پاسخ شما نمایش داده می‌شود."
            else:
                table = await answers_table(s, list(vs))
        ex_lines = []
        for e in exs:
            t = await s.get(User, e.target_id)
            q = esc((e.question or "")[:90])
            ex_lines.append(f"• {cards.name(t)}، درباره «{q}…»\n   " + (f"💬 «{esc((e.answer or '')[:200])}»" if e.answer else
                                                       f"⏳ {'منتظر پاسخ' if e.status == 'open' else 'بی‌پاسخ ماند'}"))
        sess = await s.get(Session, inc.session_id) if inc.session_id else None
        k = await s.get(Klass, inc.class_id) if inc.class_id else None
    lines = [cards.incident_head(inc)]
    if k:
        lines.append(cards.class_title(k))
    if sess:
        lines.append(f"🗓 {cards.session_label(sess, with_status=True)}")
    if inc.description:
        lines.append(f"📝 {esc(inc.description)}")
    if table:
        lines += ["", "🔎 <b>صحت‌سنجی</b>", table]
    elif mine:
        v = mine[0]
        lines += ["", f"🔎 پاسخ شما: {ORIGIN_LABEL.get(v.answer or '', '⏳ هنوز پاسخ نداده‌اید')}"]
    if ex_lines:
        lines += ["", "📝 <b>توضیحات</b>", *ex_lines]
    if inc.resolution:
        lines += ["", f"⚖️ نتیجه: {esc(inc.resolution)}"]
    if access.can(me, "incident.resolve") and inc.status not in ("resolved", "dismissed"):
        lines += ["", "⚖️ <b>تصمیم با شماست:</b> منشأ واقعی را با دکمه‌های زیر ثبت کنید، یا اول دوباره بپرسید."]
    rows: Rows = []
    if any(v.status == "pending" for v in mine):
        rows.append([("🔎 پاسخ به صحت‌سنجی", f"vq:{mine[0].id}")])
    rows.append([("📜 روند کامل از ابتدا تا الان", f"ich:{inc.chain_id or 0}")])
    if access.can(me, "incident.resolve") and inc.status not in ("resolved", "dismissed"):
        for r in resolve_buttons(inc.id)[:2]:
            rows.append(r)
        rows.append([("📝 درخواست توضیح", f"f:askexp:n={inc.id}"), ("⚪️ بستن بدون نتیجه", f"rs:{inc.id}:dismiss")])
    if access.can(me, "incident.resolve") and sess is not None:
        rows.append([("🔁 دوباره بپرس (محرمانه)", f"rv:{inc.id}")])
    rows.append(BACK_HOME)
    return "\n".join(lines), rows


async def reask_screen(app, me: User, inc_id: int) -> Screen:
    """Pick who is asked again about a case; nobody sees the others' answers."""
    from ..services.verification import parties_of
    async with app.read() as s:
        inc = await s.get(Incident, inc_id)
        if inc is None or not inc.session_id or not access.can(me, "incident.resolve"):
            return "⛔️ این کار در دسترسی شما نیست.", [BACK_HOME]
        if inc.class_id and not await access.can_see_class(s, me, inc.class_id):
            return "⛔️ دسترسی ندارید.", [BACK_HOME]
        sess = await s.get(Session, inc.session_id)
        k = await s.get(Klass, inc.class_id)
        parties = await parties_of(s, k, sess)
        pending = {v.verifier_id for v in (await s.execute(select(Verification).where(
            Verification.incident_id == inc.id, Verification.status == "pending"))).scalars()}
    text = (f"🔁 <b>دوباره بپرس</b>\n{cards.incident_head(inc)}\n{cards.class_title(k)}\n"
            f"🗓 {cards.session_label(sess, with_status=True)}\n\n"
            "از چه کسی بپرسم این جلسه واقعاً چرا برگزار نشد؟\n"
            "سؤال برای هر نفر جداگانه می‌رود و هیچ‌کس جواب بقیه را نمی‌بیند. جواب‌ها در همین پرونده جمع می‌شوند.")
    rows: Rows = []
    for p, role in parties:
        label = f"{ROLE_LABEL.get(role, role)}: {p.full_name}"
        rows.append([(f"⏳ {label} (منتظر جواب)" if p.id in pending else f"❓ {label}", f"rv:{inc.id}:{p.id}")])
    if len([p for p, _ in parties if p.id not in pending]) > 1:
        rows.append([("👥 از همه بپرس", f"rv:{inc.id}:all")])
    rows.append([("⬅️ برگشت به پرونده", f"in:{inc.id}"), *BACK_HOME])
    return text, rows


def event_line(ev: Event, names: dict[int, str], notif: dict | None = None) -> str:
    icon, label = EVENTS.get(ev.type, ("•", ev.type))
    who = names.get(ev.actor_id) if ev.actor_id else ("سیستم" if ev.source == "scheduler" else "")
    head = f"{icon} <b>{label}</b> · {jdt(ev.ts, with_weekday=False)}"
    lines = [head]
    if who:
        lines.append(f"   👤 {esc(who)}" + (f" ({ROLE_LABEL.get(ev.actor_role, '')})" if ev.actor_role in ROLE_LABEL else ""))
    if ev.summary:
        lines.append(f"   {esc(ev.summary)}")
    if notif:
        parts = []
        if notif.get("sent"):
            parts.append(f"✓{fa_num(notif['sent'])}")
        if notif.get("pending"):
            parts.append(f"⏳{fa_num(notif['pending'])}")
        if notif.get("no_account"):
            parts.append(f"بدون حساب {fa_num(notif['no_account'])}")
        if notif.get("failed"):
            parts.append(f"✗{fa_num(notif['failed'])}")
        if parts:
            lines.append("   📨 " + " ".join(parts))
    return "\n".join(lines)


async def names_map(s) -> dict[int, str]:
    return {u.id: u.full_name for u in (await s.execute(select(User))).scalars().all()}


async def chain_screen(app, me: User, chain_id: int) -> Screen:
    async with app.read() as s:
        items = await reports.chain(s, chain_id)
        names = await names_map(s)
        if items and items[0][0].class_id and not await access.can_see_class(s, me, items[0][0].class_id):
            return "⛔️ دسترسی ندارید.", [BACK_HOME]
    hide = not access.can(me, "incident.resolve")
    lines = [f"📜 <b>روند کامل</b> ({fa_num(len(items))} رویداد)"]
    for ev, notif in items[:40]:
        if hide and ev.type == "verification.answered":
            lines.append(f"🗳 <b>پاسخ صحت‌سنجی</b> · {jdt(ev.ts, with_weekday=False)}")
            continue
        lines.append(event_line(ev, names, notif))
    return "\n".join(lines), [BACK_HOME]


async def history_screen(app, me: User, *, class_id: int | None = None, student_id: int | None = None,
                         user_id: int | None = None, page: int = 0) -> Screen:
    async with app.read() as s:
        if class_id and not await access.can_see_class(s, me, class_id):
            return "⛔️ دسترسی ندارید.", [BACK_HOME]
        evs = await reports.events_for(s, class_id=class_id, student_id=student_id, user_id=user_id, limit=15 * (page + 1))
        names = await names_map(s)
    evs = evs[page * 15:]
    lines = ["📜 <b>تاریخچه رویدادها</b> (جدیدترین اول)"]
    hide = not access.can(me, "incident.resolve")
    for ev in evs:
        if hide and ev.type == "verification.answered":
            continue
        lines.append(event_line(ev, names))
    if not evs:
        lines.append("\nرویدادی ثبت نشده.")
    rows: Rows = []
    if len(evs) == 15:
        key = f"ch:{class_id}" if class_id else f"sh:{student_id}" if student_id else f"uh:{user_id}"
        rows.append([("قدیمی‌ترها ▶️", f"{key}:{page + 1}")])
    rows.append(BACK_HOME)
    return "\n".join(lines), rows


async def persona_screen(app, me: User, kind: str, entity_id: int) -> Screen:
    async with app.read() as s:
        name = await personas.entity_name(s, kind, entity_id)
        p = await personas.get(s, kind, entity_id)
        await s.commit()
    lines = [f"🧠 <b>پرسونا {personas.ENTITY_LABEL.get(kind, kind)}: {esc(name)}</b>", cards.LINE]
    lines += fmt_metrics(kind, p.metrics)
    if p.tags:
        lines.append("🏷 " + " · ".join(esc(t) for t in p.tags))
    if p.notes:
        lines.append("\n🗒 <b>یادداشت‌ها</b>")
        lines += [f"• {esc(n['text'])}" for n in p.notes[-6:]]
    if p.ai_summary:
        lines.append("\n" + render_ai(p.ai_summary))
    rows: Rows = [[("🧠 تحلیل هوشمند", f"pa:{kind}:{entity_id}"), ("🗒 یادداشت", f"f:note:k={kind},i={entity_id}")],
                  BACK_HOME]
    return "\n".join(lines), rows


def render_ai(a: dict) -> str:
    out = ["🤖 <b>تحلیل خودکار</b> <i>(بر اساس داده‌های ثبت‌شده؛ برای تصمیم‌گیری، با کادر بررسی کنید)</i>"]
    if a.get("summary"):
        out.append(esc(a["summary"]))
    for key, title in (("strengths", "💪 نقاط قوت"), ("risks", "⚠️ ریسک‌ها"), ("recommendations", "🎯 پیشنهادها")):
        if a.get(key):
            out.append(f"<b>{title}</b>")
            out += [f"• {esc(x)}" for x in a[key]]
    return "\n".join(out)


async def cancellations_to_check(app, me: User, class_id: int | None = None, limit: int = 8) -> Screen:
    """Recent cancellations a manager may want to check again (the assistant's «verify a cancellation»)."""
    async with app.read() as s:
        ids = await access.visible_class_ids(s, me)
        q = select(Incident).where(Incident.kind.in_(("cancellation", "not_reported")))
        if class_id is not None:
            q = q.where(Incident.class_id == class_id)
        if ids is not None:
            q = q.where(Incident.class_id.in_(ids or [-1]))
        incs = list((await s.execute(q.order_by(Incident.created_at.desc()).limit(limit))).scalars())
    if len(incs) == 1:
        text, rows = await incident_screen(app, me, incs[0].id)
        return ("این جلسه لغو شده است. با «🔁 دوباره بپرس» از منتور، مدرس یا سرگروه جداگانه و محرمانه "
                "می‌پرسم که چه شد.\n\n" + text), rows
    if not incs:
        return "لغوی برای بررسی پیدا نکردم.", [BACK_HOME]
    rows: Rows = [[(f"{STATUS_ICON.get(i.status, '•')} {i.title}"[:60], f"in:{i.id}")] for i in incs]
    rows.append(BACK_HOME)
    return ("🔎 <b>کدام لغو را بررسی کنم؟</b>\nروی هر مورد بزنید. در صفحه پرونده، «🔁 دوباره بپرس» سؤال را "
            "محرمانه برای منتور، مدرس یا سرگروه می‌فرستد."), rows


STATUS_ICON = {"open": "🟡", "verifying": "⏳", "confirmed": "🤝", "disputed": "⚠️", "unverified": "❔",
               "resolved": "✔️", "dismissed": "⚪️"}

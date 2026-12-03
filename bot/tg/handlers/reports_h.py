"""Dashboard and reports for managers, deputies and head mentors. Every number comes from SQL."""
from __future__ import annotations

from collections import Counter

from aiogram import F, Router
from aiogram.types import BufferedInputFile, CallbackQuery
from sqlalchemy import select

from ...db.models import Incident, Klass, Session, User
from ...services import access, classes, personas, reports
from ...services.catalog import (ATT_LABEL, INCIDENT_STATUS_ICON, INCIDENT_STATUS_LABEL, ORIGIN_ICON,
                                 ORIGIN_LABEL)
from ...ui import cards
from ...ui.fa import esc, fa_num, hm, jdate, jdt, local_now, minutes_fa, pct, utcnow
from .. import screens
from ..common import present, safe_answer
from ..kb import Rows

router = Router(name="reports")
PERIOD_ROW = [("امروز", "today"), ("۷ روز", "7d"), ("۳۰ روز", "30d"), ("این ماه", "month"), ("همه", "all")]


def _period_rows(prefix: str, cur: str) -> Rows:
    return [[(("• " if k == cur else "") + lbl, f"{prefix}:{k}") for lbl, k in PERIOD_ROW]]


def _origin_counts(c: dict) -> str:
    return " · ".join(f"{ORIGIN_ICON.get(o, '')}{ORIGIN_LABEL.get(o, o)} {fa_num(n)}" for o, n in
                      sorted(c.items(), key=lambda x: -x[1])) or "—"


async def _scope(app, me: User):
    async with app.read() as s:
        return await access.visible_class_ids(s, me)


@router.callback_query(F.data.regexp(r"^rp($|:)"))
async def cb_reports(call: CallbackQuery, app, me: User | None):
    if me is None or not access.can(me, "reports"):
        await safe_answer(call, "دسترسی ندارید.", alert=True)
        return
    p = call.data.split(":")
    what = p[1] if len(p) > 1 else "ov"
    arg = p[2] if len(p) > 2 else ("7d" if what not in ("in", "cl") else "open")
    ids = await _scope(app, me)
    if what == "ov":
        scr = await overview_screen(app, me, ids, arg)
    elif what == "cx":
        scr = await cancellations_screen(app, ids, arg, p[3] if len(p) > 3 else "origin")
    elif what == "ab":
        scr = await absences_screen(app, ids, arg, (p[3] if len(p) > 3 else "u") == "u")
    elif what == "nr":
        scr = await unreported_screen(app, ids, arg)
    elif what == "tt":
        scr = await teachers_screen(app, ids, arg)
    elif what == "mt":
        scr = await mentors_screen(app, me)
    elif what == "in":
        scr = await incidents_screen(app, ids, arg)
    elif what == "cl":
        scr = await class_report(app, me, int(arg))
    elif what == "ev":
        scr = await events_screen(app, ids, arg)
    elif what == "x":
        await export(call, app, me, ids, arg, int(p[3]) if len(p) > 3 else None)
        return
    else:
        await safe_answer(call)
        return
    await present(call, *scr)


async def overview_screen(app, me: User, ids, key: str):
    start, end, label = reports.period(key)
    async with app.read() as s:
        o = await reports.overview(s, ids, start, end)
    att = o["att"]
    total_att = sum(att.values())
    lines = [f"📊 <b>داشبورد</b> — {label}" + ("" if ids is None else " (حوزه شما)"), cards.LINE,
             f"🗓 جلسات: {fa_num(o['sessions'])} · ✅ برگزار: {fa_num(o['held'])} · 🕒 پیش‌رو: {fa_num(o['upcoming'])}",
             f"❌ لغو: <b>{fa_num(o['cancelled'])}</b> (صحت‌سنجی‌شده: {fa_num(o['cancel_verified'])})"
             + (f"\n   {_origin_counts(o['cancel_by_origin'])}" if o['cancel_by_origin'] else ""),
             f"🔁 جبرانی: {fa_num(o['makeups'])} · 🔀 جابجایی: {fa_num(o['rescheduled'])}",
             f"⏱ تأخیر مدرس: {fa_num(o['teacher_late'])} جلسه",
             f"🕳 گزارش‌نشده: {fa_num(o['unreported'])} · دیر گزارش‌شده: {fa_num(o['not_reported_flag'])}"]
    if total_att:
        lines.append(f"👥 حضور: {pct(att.get('present', 0) / total_att)} · " +
                     " · ".join(f"{ATT_LABEL.get(k, k)} {fa_num(v)}" for k, v in att.items() if k != "present"))
    lines.append(f"🚷 غیبت بدون اطلاع: <b>{fa_num(o['unnotified'])}</b>")
    lines.append(f"📂 پرونده‌های باز: {fa_num(o['open_incidents'])} (⚠️ مغایرت {fa_num(o['disputed'])} · "
                 f"❔ تأییدنشده {fa_num(o['unverified'])} · 🔎 در حال صحت‌سنجی {fa_num(o['verifying'])})")
    n = o["notif"]
    if n:
        lines.append(f"📨 اعلان‌ها: ارسال {fa_num(n.get('sent', 0))} · در صف {fa_num(n.get('pending', 0))} · "
                     f"بدون حساب {fa_num(n.get('no_account', 0))} · ناموفق {fa_num(n.get('failed', 0))}")
    rows = _period_rows("rp:ov", key)
    rows += [[("❌ لغوها", f"rp:cx:{key}:origin"), ("🚷 غیبت بدون اطلاع", f"rp:ab:{key}:u")],
             [("🕳 جلسات گزارش‌نشده", f"rp:nr:{key}"), ("📂 پرونده‌ها", "rp:in:open")],
             [("👨‍🏫 مدرس‌ها", f"rp:tt:{key}"), ("🤝 منتورها", "rp:mt")],
             [("📜 رویدادها", f"rp:ev:{key}"), ("📥 خروجی اکسل", f"rp:x:{key}")], screens.BACK_HOME]
    return "\n".join(lines), rows


async def cancellations_screen(app, ids, key: str, by: str):
    start, end, label = reports.period(key)
    async with app.read() as s:
        rows_c = await reports.cancellations(s, ids, start, end)
    groups = reports.group_cancellations(rows_c, by)
    title = {"origin": "به تفکیک منشأ", "class": "به تفکیک کلاس", "teacher": "به تفکیک مدرس"}[by]
    lines = [f"❌ <b>لغو جلسات</b> — {label} ({fa_num(len(rows_c))})", f"<i>{title}</i>"]
    for name, n, c in groups[:15]:
        detail = "" if by == "origin" else f" — {_origin_counts(dict(c))}"
        lines.append(f"• {esc(name)}: <b>{fa_num(n)}</b>{detail}")
    lines.append(cards.LINE)
    lines.append("<b>آخرین موارد</b> (✓ = منشأ صحت‌سنجی‌شده)")
    btn: Rows = []
    for sess, k, t, inc in rows_c[:10]:
        o = sess.cancel_origin_verified or sess.cancel_origin
        mark = "✓" if sess.cancel_origin_verified else "?"
        lines.append(f"{jdate(sess.start_at, with_weekday=False)} {hm(sess.start_at)} · {esc(k.title)} · "
                     f"{ORIGIN_LABEL.get(o or '', '—')} {mark}")
        if inc:
            btn.append([(f"📂 {k.title} {jdate(sess.start_at, with_weekday=False)}"[:60], f"in:{inc.id}")])
    rows: Rows = [[(("• " if b == by else "") + lbl, f"rp:cx:{key}:{b}") for lbl, b in
                   (("منشأ", "origin"), ("کلاس", "class"), ("مدرس", "teacher"))]]
    rows += [[(("• " if k2 == key else "") + lbl, f"rp:cx:{k2}:{by}") for lbl, k2 in PERIOD_ROW]]
    rows += btn[:8]
    rows.append([("⬅️ داشبورد", f"rp:ov:{key}"), *screens.BACK_HOME])
    return "\n".join(lines), rows


async def absences_screen(app, ids, key: str, only_unnotified: bool):
    start, end, label = reports.period(key)
    async with app.read() as s:
        rows_a = await reports.absences(s, ids, start, end, only_unnotified)
    head = "🚷 <b>غیبت‌های بدون اطلاع</b>" if only_unnotified else "👥 <b>غیبت و تأخیر دانشجوها</b>"
    lines = [f"{head} — {label} ({fa_num(len(rows_a))})"]
    per_student = Counter(st.full_name for a, sess, st, k in rows_a)
    if per_student:
        lines.append("<i>بیشترین تکرار:</i> " + " · ".join(f"{esc(n)} {fa_num(c)}" for n, c in per_student.most_common(5)))
    lines.append(cards.LINE)
    ack = {"knew": "منتور خبر داشت", "followed": "منتور پیگیری می‌کند", "unknown": "منتور خبر نداشت"}
    for a, sess, st, k in rows_a[:25]:
        extra = ""
        if a.status == "late" and a.late_min:
            extra = f" ({minutes_fa(a.late_min)})"
        state = ack.get(a.mentor_ack or "", "⏳ منتظر پاسخ منتور" if a.status == "absent" and a.notified is False else "")
        lines.append(f"• {jdate(sess.start_at, with_weekday=False)} · ج{fa_num(sess.seq or '–')} · {esc(k.title)} · "
                     f"{esc(st.full_name)}: {ATT_LABEL.get(a.status, a.status)}{extra}" + (f" — {state}" if state else ""))
    if not rows_a:
        lines.append("موردی نیست. 🌿")
    tog = "a" if only_unnotified else "u"
    rows: Rows = [[("👥 همه غیبت‌ها و تأخیرها" if only_unnotified else "🚷 فقط بدون اطلاع", f"rp:ab:{key}:{tog}")]]
    rows += [[(("• " if k2 == key else "") + lbl, f"rp:ab:{k2}:{'u' if only_unnotified else 'a'}") for lbl, k2 in PERIOD_ROW]]
    rows.append([("⬅️ داشبورد", f"rp:ov:{key}"), *screens.BACK_HOME])
    return "\n".join(lines), rows


async def unreported_screen(app, ids, key: str):
    start, end, label = reports.period(key)
    now = utcnow()
    async with app.read() as s:
        q = select(Session).where(Session.start_at <= now)
        if start:
            q = q.where(Session.start_at >= start)
        if end:
            q = q.where(Session.start_at < end)
        if ids is not None:
            q = q.where(Session.class_id.in_(ids or {-1}))
        ss = [x for x in (await s.execute(q.order_by(Session.start_at.desc()))).scalars().all()
              if x.not_reported or (x.status in ("scheduled", "started") and
                                    x.start_at.timestamp() + x.duration_min * 60 < now.timestamp())]
        items = []
        for x in ss[:25]:
            k = await s.get(Klass, x.class_id)
            t = await s.get(User, x.teacher_id) if x.teacher_id else None
            inc = (await s.execute(select(Incident).where(Incident.session_id == x.id, Incident.kind == "not_reported"))).scalars().first()
            items.append((x, k, t, inc))
    lines = [f"🕳 <b>جلسات بدون گزارش</b> — {label} ({fa_num(len(ss))})",
             "<i>جلساتی که مدرس شروع/برگزاری یا لغوشان را به‌موقع ثبت نکرد.</i>", cards.LINE]
    rows: Rows = []
    for x, k, t, inc in items:
        state = "هنوز نامشخص" if x.status in ("scheduled", "started") else f"بعداً: {cards.session_status(x)}"
        lines.append(f"• {jdt(x.start_at, with_weekday=False)} · {esc(k.title)} ج{fa_num(x.seq or '–')} · "
                     f"{cards.name(t)} · {state}")
        rows.append([(f"{k.title} · {jdate(x.start_at, with_weekday=False)}"[:60], f"in:{inc.id}" if inc else f"se:{x.id}")])
    if not items:
        lines.append("موردی نیست. 🌿")
    rows = rows[:10] + _period_rows("rp:nr", key)
    rows.append([("⬅️ داشبورد", f"rp:ov:{key}"), *screens.BACK_HOME])
    return "\n".join(lines), rows


async def teachers_screen(app, ids, key: str):
    start, end, label = reports.period(key)
    async with app.read() as s:
        table = await reports.teacher_table(s, ids, start, end)
    lines = [f"👨‍🏫 <b>عملکرد مدرس‌ها</b> — {label}", "<i>جلسات موعدرسیده · برگزار · لغو (از طرف مدرس) · تأخیر · گزارش‌نشده</i>",
             cards.LINE]
    rows: Rows = []
    for r in table[:20]:
        u = r["user"]
        lines.append(f"• <b>{esc(u.full_name)}</b>: {fa_num(r['due'])} · ✅{fa_num(r['held'])} · ❌{fa_num(r['cancelled'])}"
                     f" ({fa_num(r['by_teacher'])}) · ⏱{fa_num(r['late'])}"
                     + (f" (میانگین {fa_num(r['avg_late'])}′، بی‌اطلاع {fa_num(r['unannounced_late'])})" if r["late"] else "")
                     + f" · 🕳{fa_num(r['not_reported'])}")
        rows.append([(f"👨‍🏫 {u.full_name}"[:60], f"us:{u.id}")])
    if not table:
        lines.append("داده‌ای نیست.")
    rows = rows[:10] + _period_rows("rp:tt", key)
    rows.append([("⬅️ داشبورد", f"rp:ov:{key}"), *screens.BACK_HOME])
    return "\n".join(lines), rows


async def mentors_screen(app, me: User):
    async with app.read() as s:
        uids = await access.scoped_user_ids(s, me)
        table = await reports.mentor_table(s, uids)
    lines = ["🤝 <b>عملکرد منتورها</b>", "<i>دانشجو · صحت‌سنجی پاسخ‌داده/پرسیده · بی‌پاسخ · میانگین زمان پاسخ · "
             "غیبت بدون اطلاع دانشجوها · بی‌خبر بوده</i>", cards.LINE]
    rows: Rows = []
    for r in table[:20]:
        u = r["user"]
        avg = f" · ⌚{fa_num(r['verif_avg_min'])}′" if r.get("verif_avg_min") is not None else ""
        lines.append(f"• <b>{esc(u.full_name)}</b>: 🎓{fa_num(r.get('students', 0))} · 🔎{fa_num(r.get('verif_answered', 0))}/"
                     f"{fa_num(r.get('verif_asked', 0))} · ⌛️{fa_num(r.get('verif_expired', 0))}{avg} · "
                     f"🚷{fa_num(r.get('unnotified_absences', 0))} · بی‌خبر {fa_num(r.get('acks_unaware', 0))}")
        rows.append([(f"🤝 {u.full_name}"[:60], f"us:{u.id}")])
    if not table:
        lines.append("داده‌ای نیست.")
    rows = rows[:12]
    rows.append([("⬅️ داشبورد", "rp:ov:7d"), *screens.BACK_HOME])
    return "\n".join(lines), rows


async def incidents_screen(app, ids, status: str):
    async with app.read() as s:
        incs = await reports.incidents(s, ids, None if status == "all" else status, limit=30)
    title = {"open": "باز", "disputed": "دارای مغایرت", "unverified": "تأییدنشده", "resolved": "رسیدگی‌شده",
             "all": "همه"}.get(status, status)
    lines = [f"⚖️ <b>پرونده‌ها</b> — {title} ({fa_num(len(incs))})"]
    rows: Rows = [[(("• " if st == status else "") + lbl, f"rp:in:{st}") for lbl, st in
                   (("باز", "open"), ("مغایرت", "disputed"), ("تأییدنشده", "unverified"))],
                  [(("• " if st == status else "") + lbl, f"rp:in:{st}") for lbl, st in
                   (("رسیدگی‌شده", "resolved"), ("همه", "all"))]]
    for inc in incs[:20]:
        rows.append([(f"{INCIDENT_STATUS_ICON.get(inc.status, '•')} {inc.title}"[:60], f"in:{inc.id}")])
    if incs:
        shown = sorted({inc.status for inc in incs[:20]})
        lines.append("برای دیدن جزئیات و تصمیم، روی هر پرونده بزنید.")
        lines.append(" · ".join(f"{INCIDENT_STATUS_ICON.get(x, '•')} {INCIDENT_STATUS_LABEL.get(x, x)}" for x in shown))
    else:
        lines.append("\nپرونده‌ای نیست. 🌿")
    rows.append(screens.BACK_HOME)
    return "\n".join(lines), rows


async def class_report(app, me: User, class_id: int):
    async with app.read() as s:
        if not await access.can_see_class(s, me, class_id):
            return "⛔️ دسترسی ندارید.", [screens.BACK_HOME]
        k = await s.get(Klass, class_id)
        prog = await classes.progress(s, k)
        m = await personas.class_metrics(s, class_id)
        evs = await reports.events_for(s, class_id=class_id, types=("staff.teacher_changed", "staff.mentor_changed",
                                                                    "session.rescheduled", "session.cancelled",
                                                                    "class.extended"), limit=10)
        ss = await classes.sessions_of(s, class_id)
    lines = [f"📊 <b>گزارش کامل</b> {cards.class_title(k)}", cards.LINE]
    lines += screens.fmt_metrics("class", m)
    lines.append(f"🗓 جلسات: {fa_num(prog['held'])} برگزار از {fa_num(prog['total'])} · لغو {fa_num(prog['cancelled'])} · "
                 f"پیش‌رو {fa_num(prog['upcoming'])} · جبرانیِ معوق {fa_num(prog['pending_makeups'])}")
    if prog.get("next"):
        lines.append(f"⏭ جلسه بعد: {jdt(prog['next'].start_at)}" + (" (آخرین جلسه)" if prog.get("next_is_last") else ""))
    if prog.get("last"):
        lines.append(f"🏁 پایان پیش‌بینی‌شده: {jdate(prog['last'].start_at)}")
    lines.append(cards.LINE)
    lines.append("<b>جلسات</b>")
    for x in ss[-14:]:
        extra = ""
        if x.status == "cancelled":
            extra = f" · {ORIGIN_LABEL.get(x.cancel_origin_verified or x.cancel_origin or '', '')}"
        if x.teacher_late_min:
            extra += f" · ⏱{fa_num(x.teacher_late_min)}′"
        lines.append(f"{cards.session_short(x)}{extra}")
    if evs:
        lines.append(cards.LINE)
        lines.append("<b>تغییرات مهم</b>")
        for e in evs:
            lines.append(f"• {jdate(e.ts, with_weekday=False)}: {esc(e.summary)}")
    rows: Rows = [[("📜 تاریخچه کامل", f"ch:{class_id}:0"), ("📥 اکسل این کلاس", f"rp:x:all:{class_id}")],
                  [("📚 کارت کلاس", f"cl:{class_id}"), *screens.BACK_HOME]]
    return "\n".join(lines), rows


async def events_screen(app, ids, key: str):
    start, end, label = reports.period(key)
    async with app.read() as s:
        evs = await reports.events_for(s, class_ids=ids, limit=40)
        names = await screens.names_map(s)
    evs = [e for e in evs if (start is None or e.ts >= start) and (end is None or e.ts < end)]
    lines = [f"📜 <b>آخرین رویدادها</b> — {label}"]
    for e in evs[:20]:
        if e.type == "verification.answered":
            continue
        lines.append(screens.event_line(e, names))
    if not evs:
        lines.append("رویدادی نیست.")
    rows = _period_rows("rp:ev", key)
    rows.append([("⬅️ داشبورد", f"rp:ov:{key}"), *screens.BACK_HOME])
    return "\n".join(lines), rows


async def export(call: CallbackQuery, app, me: User, ids, key: str, class_id: int | None) -> None:
    start, end, label = reports.period(key)
    if class_id is not None:
        async with app.read() as s:
            if not await access.can_see_class(s, me, class_id):
                await safe_answer(call, "دسترسی ندارید.", alert=True)
                return
        ids = {class_id}
    await safe_answer(call, "⏳ در حال ساخت فایل…")
    async with app.read() as s:
        data = await reports.export_xlsx(s, ids, start, end)
    name = f"report-{local_now().strftime('%Y%m%d-%H%M')}.xlsx"
    await call.message.answer_document(BufferedInputFile(data, filename=name),
                                       caption=f"📥 گزارش {label}" + (" (یک کلاس)" if class_id else ""))

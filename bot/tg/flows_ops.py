"""Flows for day-to-day operations: cancel, delay, start, attendance, absence notice, reschedule, makeup."""
from __future__ import annotations

from datetime import date, datetime, time

from sqlalchemy import select

from ..db.models import Enrollment, Klass, Session, Student, User
from ..services import access, audience, classes, prefs, requests, sessions
from ..services.catalog import ADMIN, DEPUTY, HEAD, MENTOR, ORIGIN_LABEL, TEACHER
from ..services.sessions import DomainError
from ..ui import cards
from ..ui.fa import esc, fa_num, jdate, jdt, local_combine, minutes_fa, utcnow
from . import options as O
from .wizard import Ctx, Flow, Step, register

REASONS = [("🤒 بیماری", "بیماری"), ("✈️ سفر", "سفر"), ("🌐 مشکل اینترنت/فنی", "مشکل فنی یا اینترنت"),
           ("🏖 تعطیلی", "تعطیلی"), ("📌 کار ضروری پیش آمد", "کار ضروری پیش‌آمده")]
MINUTES = [(f"{fa_num(m)} دقیقه", str(m)) for m in (5, 10, 15, 20, 30, 45)]


def _when_dt(v: dict, dkey: str, tkey: str) -> datetime | None:
    if not v.get(dkey) or not v.get(tkey):
        return None
    h, m = v[tkey].split(":")
    return local_combine(date.fromisoformat(v[dkey]), time(int(h), int(m)))


async def _load(ctx: Ctx, v: dict) -> tuple[Klass | None, Session | None, User | None]:
    async with ctx.app.read() as s:
        k = await s.get(Klass, int(v["class"])) if O.int_or_none(v.get("class")) else None
        sess = await s.get(Session, int(v["session"])) if O.int_or_none(v.get("session")) else None
        if k is None and sess is not None:
            k = await s.get(Klass, sess.class_id)
        teacher = None
        if sess and sess.teacher_id:
            teacher = await s.get(User, sess.teacher_id)
        elif k:
            teacher = await audience.class_teacher(s, k.id)
        return k, sess, teacher


async def _guard(u, me: User, class_id: int, action: str) -> None:
    if not await access.can_act_on_class(u.s, me, class_id, action):
        raise DomainError("این کار برای این کلاس در دسترسی شما نیست.")


def _class_btn(k: Klass) -> list[tuple[str, str]]:
    return [("📚 مشاهده کلاس", f"cl:{k.id}")]


def _time_step(key: str, label: str, when=None) -> Step:
    return Step(key, "time", f"⏰ ساعت {label} را انتخاب کنید یا بنویسید:", label=f"ساعت {label}", when=when)


# ------------------------------------------------------------------ cancel
async def _origin_options(ctx: Ctx, v: dict) -> list[tuple[str, str]]:
    me = ctx.me
    opts = []
    if me.has(MENTOR, HEAD) and not me.has(ADMIN, DEPUTY):
        opts += [("🎓 دانشجو خبر داد که نمی‌آید", "student"), ("👨‍🏫 مدرس خبر داد که نمی‌تواند", "teacher")]
        if me.has(HEAD):
            opts.append(("🏛 تصمیم آکادمی", "academy"))
    if me.has(TEACHER) and not me.has(ADMIN, DEPUTY):
        opts = [("👨‍🏫 خودم (مدرس) نمی‌توانم", "teacher"), ("🎓 دانشجو خبر داد که نمی‌آید", "student")] + \
               [o for o in opts if o[1] not in ("teacher", "student")]
    if me.has(ADMIN, DEPUTY):
        opts = [("🏛 تصمیم آکادمی", "academy"), ("👨‍🏫 درخواست مدرس", "teacher"), ("🎓 درخواست دانشجو", "student")]
    return opts


MAKEUP = [("➕ اضافه به انتهای دوره", "end"), ("📅 تعیین زمان مشخص", "set"),
          ("⏳ در پلتفرم تعیین می‌شود", "later"), ("🚫 جبرانی ندارد", "none")]
# mentors and head mentors don't know the teacher's free time, so they can't pick a time or drop the make-up
MENTOR_MAKEUP = ("end", "later")


def _makeup_choices(me: User) -> list[tuple[str, str]]:
    if me.has(ADMIN, DEPUTY, TEACHER):
        return MAKEUP
    return [o for o in MAKEUP if o[1] in MENTOR_MAKEUP]


async def _makeup_options(ctx: Ctx, v: dict) -> list[tuple[str, str]]:
    return _makeup_choices(ctx.me)


async def cancel_preview(ctx: Ctx, v: dict) -> str:
    k, sess, teacher = await _load(ctx, v)
    lines = [cards.class_title(k), f"🗓 {cards.session_label(sess)}", f"👨‍🏫 مدرس: {cards.name(teacher)}",
             f"منشأ: <b>{ORIGIN_LABEL.get(v['origin'], v['origin'])}</b>"]
    if v.get("noshow") == "1":
        lines.append("🚫 دانشجو سر کلاس حاضر نشد (غیبت برای دانشجو ثبت و منتور در جریان قرار می‌گیرد).")
    if v.get("reason") not in (None, "-"):
        lines.append(f"📝 دلیل: {esc(v['reason'])}")
    mk = {"end": "اضافه به انتهای دوره", "later": "در پلتفرم تعیین می‌شود", "none": "ندارد"}.get(v["makeup"])
    if v["makeup"] == "set":
        mk = jdt(_when_dt(v, "mdate", "mtime"))
    lines.append(f"🔁 جبرانی: {mk}")
    async with ctx.app.read() as s:
        verify = await prefs.get(s, "verification")
        mentors = await audience.class_mentors(s, k.id)
        groups = await audience.chats(s, "class", class_id=k.id)
        if v["makeup"] == "set":
            conf = await classes.teacher_conflicts(s, teacher.id if teacher else None, _when_dt(v, "mdate", "mtime"),
                                                   sess.duration_min)
            if conf:
                lines.append(f"⚠️ زمان جبرانی با {fa_num(len(conf))} جلسه دیگر مدرس تداخل دارد.")
    lines.append("")
    lines.append(f"📨 اطلاع‌رسانی: {'گروه کلاس، ' if groups else ''}مدرس، {fa_num(len(mentors))} منتور، سرگروه و گروه مدیریت")
    if verify and not (v["origin"] == "academy" and ctx.me.has(ADMIN, DEPUTY)):
        lines.append("🔎 بعد از ثبت، از مدرس، منتور و سرگروه جداگانه و محرمانه پرسیده می‌شود چه اتفاقی افتاده.")
    return "\n".join(lines)


async def cancel_commit(ctx: Ctx, v: dict):
    async with ctx.app.unit(ctx.me.id) as u:
        sess = await u.s.get(Session, int(v["session"]))
        await _guard(u, ctx.me, sess.class_id, "session.cancel")
        if v["makeup"] not in {o[1] for o in _makeup_choices(ctx.me)}:
            raise DomainError("زمان جلسه جبرانی را مدرس یا مدیریت تعیین می‌کند. «اضافه به انتهای دوره» یا "
                              "«در پلتفرم تعیین می‌شود» را انتخاب کنید.")
        reason = "" if v.get("reason") in (None, "-") else v["reason"]
        inc = await sessions.cancel_session(u, sess, v["origin"], reason, v["makeup"] if v["makeup"] != "set" else "later",
                                            makeup_at=_when_dt(v, "mdate", "mtime") if v["makeup"] == "set" else None,
                                            no_show=v.get("noshow") == "1")
        k = await u.s.get(Klass, sess.class_id)
        inc_id, status = inc.id, inc.status
    extra = "\n🔎 صحت‌سنجی آغاز شد." if status == "verifying" else ""
    return (f"✅ لغو جلسه ثبت شد و به افراد مرتبط اطلاع داده شد.\n📂 پرونده #{fa_num(inc_id)}{extra}",
            [[("📂 پرونده", f"in:{inc_id}"), *_class_btn(k)]])


register(Flow(
    "cancel", "❌ لغو جلسه",
    [Step("class", "pick", "کدام کلاس؟", "کلاس", O.classes_for("session.cancel")),
     Step("session", "pick", "کدام جلسه لغو می‌شود؟", "جلسه", O.sessions_for("cancelable")),
     Step("origin", "pick", "لغو از طرف چه کسی است؟", "منشأ", _origin_options),
     Step("reason", "text", "دلیل را کوتاه بنویسید یا یکی را انتخاب کنید (اختیاری):", "دلیل", optional=True, quick=REASONS),
     Step("makeup", "pick", "جلسه جبرانی؟", "جبرانی", _makeup_options, auto_single=False),
     Step("mdate", "date", "📅 تاریخ جلسه جبرانی:", "تاریخ جبرانی", when=lambda v: v.get("makeup") == "set"),
     _time_step("mtime", "جبرانی", when=lambda v: v.get("makeup") == "set")],
    cancel_preview, cancel_commit, allowed=lambda u: access.can(u, "session.cancel")))


# ------------------------------------------------------------------ teacher: delay / start / lateness
async def delay_preview(ctx: Ctx, v: dict) -> str:
    k, sess, teacher = await _load(ctx, v)
    t = f"{cards.class_title(k)}\n🗓 {cards.session_label(sess)}\n⏳ تأخیر: <b>{minutes_fa(v['minutes'])}</b>"
    if v.get("note") not in (None, "-"):
        t += f"\n📝 {esc(v['note'])}"
    async with ctx.app.read() as s:
        if await prefs.get(s, "class_group_delay_notice") and await audience.chats(s, "class", class_id=k.id):
            t += "\n\n📢 به گروه کلاس هم اطلاع داده می‌شود."
    return t


async def delay_commit(ctx: Ctx, v: dict):
    async with ctx.app.unit(ctx.me.id) as u:
        sess = await u.s.get(Session, int(v["session"]))
        await _guard(u, ctx.me, sess.class_id, "session.late")
        await sessions.announce_delay(u, sess, int(v["minutes"]), "" if v.get("note") in (None, "-") else v["note"])
    return "✅ تأخیر اعلام شد. ممنون که خبر دادید 🙏", None


register(Flow(
    "delay", "⏳ اعلام تأخیر",
    [Step("class", "pick", "کدام کلاس؟", "کلاس", O.classes_for("session.late")),
     Step("session", "pick", "کدام جلسه؟", "جلسه", O.sessions_for("today")),
     Step("minutes", "number", "حدوداً چند دقیقه دیرتر می‌رسید؟", "تأخیر", quick=MINUTES),
     Step("note", "text", "توضیح کوتاه (اختیاری):", "توضیح", optional=True)],
    delay_preview, delay_commit, allowed=lambda u: access.can(u, "session.late")))


async def start_preview(ctx: Ctx, v: dict) -> str:
    k, sess, teacher = await _load(ctx, v)
    late = int((utcnow() - sess.start_at).total_seconds() // 60)
    t = f"{cards.class_title(k)}\n🗓 {cards.session_label(sess)}\n▶️ زمان شروع: الان"
    if late >= ctx.app.settings.late_threshold_min:
        t += f"\n⏱ {minutes_fa(late)} از زمان برنامه گذشته؛ به‌عنوان تأخیر ثبت می‌شود."
    return t


async def start_commit(ctx: Ctx, v: dict):
    async with ctx.app.unit(ctx.me.id) as u:
        sess = await u.s.get(Session, int(v["session"]))
        await _guard(u, ctx.me, sess.class_id, "session.report")
        await sessions.mark_started(u, sess)
        sid = sess.id
    return "▶️ شروع جلسه ثبت شد. بعد از کلاس حضور و غیاب را ثبت کنید.", [[("✅ پایان کلاس و حضور و غیاب", f"f:held:s={sid}")]]


register(Flow(
    "start", "▶️ شروع کلاس",
    [Step("class", "pick", "کدام کلاس؟", "کلاس", O.classes_for("session.report")),
     Step("session", "pick", "کدام جلسه؟", "جلسه", O.sessions_for("today"))],
    start_preview, start_commit, allowed=lambda u: access.can(u, "session.report")))


async def held_preview(ctx: Ctx, v: dict) -> str:
    k, sess, teacher = await _load(ctx, v)
    att = v.get("att") or {}
    lines = [cards.class_title(k), f"🗓 {cards.session_label(sess)}"]
    if att:
        async with ctx.app.read() as s:
            for sid, st in att.items():
                if st != "present":
                    stu = await s.get(Student, int(sid))
                    icon = {"absent": "❌ غایب", "late": "⏰ با تأخیر", "excused": "🟡 غیبت با اطلاع"}[st]
                    lines.append(f"• {esc(stu.full_name)}: {icon}")
        if all(x == "present" for x in att.values()):
            lines.append("✅ همه حاضر")
    elif v.get("att") == {}:
        lines.append("✅ همه حاضر")
    if v.get("note") not in (None, "-"):
        lines.append(f"📝 {esc(v['note'])}")
    lines.append("\nغیبت‌هایی که از قبل اطلاع داده نشده‌اند، برای پیگیری به منتور دانشجو ارسال می‌شوند.")
    return "\n".join(lines)


async def held_commit(ctx: Ctx, v: dict):
    async with ctx.app.unit(ctx.me.id) as u:
        sess = await u.s.get(Session, int(v["session"]))
        await _guard(u, ctx.me, sess.class_id, "session.report")
        rows = await audience.active_enrollments(u.s, sess.class_id)
        given = v.get("att") or {}
        att = {st.id: (given.get(str(st.id), "present"), None) for _, st in rows}
        await sessions.mark_held(u, sess, att, "" if v.get("note") in (None, "-") else v["note"])
        k = await u.s.get(Klass, sess.class_id)
        prog = await classes.progress(u.s, k)
        sid = sess.id
    tail = ""
    if k.status == "finished":
        tail = "\n🎓 این آخرین جلسه بود؛ پایان کلاس اعلام شد."
    elif prog.get("next_is_last"):
        tail = "\n🏁 جلسه بعد، آخرین جلسه این کلاس است."
    rows_btn = [[("📚 ثبت محتوای این جلسه", f"ct:{sid}")]]
    return f"✅ برگزاری جلسه و حضور و غیاب ثبت شد.{tail}", rows_btn


register(Flow(
    "held", "✅ ثبت برگزاری و حضور و غیاب",
    [Step("class", "pick", "کدام کلاس؟", "کلاس", O.classes_for("session.report")),
     Step("session", "pick", "کدام جلسه؟", "جلسه", O.sessions_for("reportable")),
     Step("att", "attendance", "👥 حضور و غیاب:", "حضور و غیاب", O.attendance_students()),
     Step("note", "text", "یادداشت جلسه (اختیاری):", "یادداشت", optional=True)],
    held_preview, held_commit, allowed=lambda u: access.can(u, "session.report")))


async def tlate_preview(ctx: Ctx, v: dict) -> str:
    k, sess, teacher = await _load(ctx, v)
    return (f"{cards.class_title(k)}\n🗓 {cards.session_label(sess)}\n👨‍🏫 {cards.name(teacher)}\n"
            f"⏱ تأخیر: <b>{minutes_fa(v['minutes'])}</b>" + (f"\n📝 {esc(v['note'])}" if v.get("note") not in (None, "-") else ""))


async def tlate_commit(ctx: Ctx, v: dict):
    async with ctx.app.unit(ctx.me.id) as u:
        sess = await u.s.get(Session, int(v["session"]))
        await _guard(u, ctx.me, sess.class_id, "session.late")
        await sessions.record_teacher_late(u, sess, int(v["minutes"]), "" if v.get("note") in (None, "-") else v["note"])
    return "✅ تأخیر ثبت شد.", None


register(Flow(
    "tlate", "⏱ ثبت تأخیر مدرس",
    [Step("class", "pick", "کدام کلاس؟", "کلاس", O.classes_for("session.late")),
     Step("session", "pick", "کدام جلسه؟", "جلسه", O.sessions_for("late")),
     Step("minutes", "number", "چند دقیقه تأخیر؟", "تأخیر", quick=MINUTES),
     Step("note", "text", "توضیح (اختیاری):", "توضیح", optional=True)],
    tlate_preview, tlate_commit, allowed=lambda u: access.can(u, "session.late")))


# ------------------------------------------------------------------ mentor: absence / lateness notice
def _enr_cat(v: dict) -> str:
    return str(v.get("enr", "")).split(".")[-1] if v.get("enr") else ""


async def prenotify_sessions(ctx: Ctx, v: dict) -> list[tuple[str, str]]:
    eid = O.int_or_none(v.get("enr"))
    if not eid:
        return []
    async with ctx.app.read() as s:
        e = await s.get(Enrollment, eid)
    return await O.sessions_for("upcoming")(ctx, {"class": str(e.class_id)})


async def prenotify_preview(ctx: Ctx, v: dict) -> str:
    async with ctx.app.read() as s:
        e = await s.get(Enrollment, O.int_or_none(v["enr"]))
        st = await s.get(Student, e.student_id)
        k = await s.get(Klass, e.class_id)
        sess = await s.get(Session, int(v["session"]))
    what = "غیبت" if v["kind"] == "absent" else f"تأخیر {minutes_fa(v.get('minutes') or 0)}"
    lines = [f"🎓 {cards.name(st)}", cards.class_title(k), f"🗓 {cards.session_label(sess)}", f"📨 اطلاع: <b>{what}</b>"]
    if v.get("note") not in (None, "-"):
        lines.append(f"📝 {esc(v['note'])}")
    if v.get("pcancel") == "cancel":
        lines.append("\n❌ چون کلاس خصوصی است، این جلسه «لغو از طرف دانشجو» ثبت می‌شود و صحت‌سنجی انجام می‌شود.")
    else:
        lines.append("\nبه مدرس اطلاع داده می‌شود و در حضور و غیاب «با اطلاع» ثبت می‌شود.")
    return "\n".join(lines)


async def prenotify_commit(ctx: Ctx, v: dict):
    async with ctx.app.unit(ctx.me.id) as u:
        e = await u.s.get(Enrollment, O.int_or_none(v["enr"]))
        sess = await u.s.get(Session, int(v["session"]))
        if sess.class_id != e.class_id:
            raise DomainError("جلسه با کلاس دانشجو هم‌خوان نیست.")
        await _guard(u, ctx.me, e.class_id, "attendance.prenotify")
        note = "" if v.get("note") in (None, "-") else v["note"]
        st = await u.s.get(Student, e.student_id)
        if v.get("pcancel") == "cancel":
            inc = await sessions.cancel_session(u, sess, "student", note or f"اطلاع غیبت {st.full_name}", "later")
            return f"✅ جلسه لغو (از طرف دانشجو) ثبت شد. پرونده #{fa_num(inc.id)}", [[("📂 پرونده", f"in:{inc.id}")]]
        await sessions.prenotify(u, sess, st, v["kind"], v.get("minutes"), note)
    return "✅ اطلاع ثبت شد و به مدرس رسید.", None


register(Flow(
    "prenotify", "📨 اطلاع غیبت/تأخیر دانشجو",
    [Step("enr", "pick", "کدام دانشجو؟ (دانشجو — کلاس)", "دانشجو", O.enrollments_in_scope()),
     Step("session", "pick", "برای کدام جلسه؟", "جلسه", prenotify_sessions),
     Step("kind", "pick", "غیبت یا تأخیر؟", "نوع", O.static([("❌ غیبت", "absent"), ("⏰ تأخیر", "late")]), auto_single=False),
     Step("minutes", "number", "حدوداً چند دقیقه تأخیر؟", "تأخیر", quick=MINUTES, when=lambda v: v.get("kind") == "late"),
     Step("pcancel", "pick", "کلاس خصوصی است. با غیبت دانشجو جلسه برگزار نمی‌شود. چه ثبت شود؟", "ثبت به‌عنوان",
          O.static([("❌ لغو جلسه (از طرف دانشجو)", "cancel"), ("📝 فقط ثبت غیبت", "only")]), auto_single=False,
          when=lambda v: v.get("kind") == "absent" and _enr_cat(v) == "p"),
     Step("note", "text", "توضیح (اختیاری):", "توضیح", optional=True)],
    prenotify_preview, prenotify_commit, allowed=lambda u: access.can(u, "attendance.prenotify")))


# ------------------------------------------------------------------ reschedule / makeup / extra
async def resched_preview(ctx: Ctx, v: dict) -> str:
    k, sess, teacher = await _load(ctx, v)
    new = _when_dt(v, "date", "time")
    lines = [cards.class_title(k), f"🗓 جلسه: {cards.session_label(sess)}", f"⏭ زمان جدید: <b>{jdt(new)}</b>"]
    if v.get("reason") not in (None, "-"):
        lines.append(f"📝 {esc(v['reason'])}")
    async with ctx.app.read() as s:
        conf = await classes.teacher_conflicts(s, teacher.id if teacher else None, new, sess.duration_min, sess.id)
    if conf:
        lines.append(f"⚠️ این زمان با {fa_num(len(conf))} جلسه دیگر مدرس تداخل دارد.")
    if new < utcnow():
        lines.append("⚠️ زمان جدید در گذشته است.")
    if access.direct_schedule_change(ctx.me, teacher.id if teacher else None):
        lines.append("\nبلافاصله اعمال و به گروه کلاس، مدرس و منتورها اطلاع داده می‌شود.")
    else:
        lines.append(f"\n📮 به‌صورت درخواست برای {cards.name(teacher)} ارسال می‌شود و پس از تأیید اعمال می‌شود.")
    return "\n".join(lines)


async def resched_commit(ctx: Ctx, v: dict):
    new = _when_dt(v, "date", "time")
    reason = "" if v.get("reason") in (None, "-") else v["reason"]
    async with ctx.app.unit(ctx.me.id) as u:
        sess = await u.s.get(Session, int(v["session"]))
        await _guard(u, ctx.me, sess.class_id, "session.reschedule")
        if access.direct_schedule_change(ctx.me, sess.teacher_id):
            await sessions.reschedule(u, sess, new, reason)
            return f"✅ جلسه به {jdt(new)} منتقل شد و اطلاع‌رسانی انجام شد.", None
        req = await requests.create(u, "reschedule", sess, new, reason)
        return f"📮 درخواست #{fa_num(req.id)} برای مدرس ارسال شد. نتیجه را خبر می‌دهم.", None


register(Flow(
    "resched", "🔀 جابجایی جلسه",
    [Step("class", "pick", "کدام کلاس؟", "کلاس", O.classes_for("session.reschedule")),
     Step("session", "pick", "کدام جلسه جابجا شود؟", "جلسه", O.sessions_for("upcoming")),
     Step("date", "date", "📅 به چه روزی؟", "تاریخ جدید"),
     _time_step("time", "جدید"),
     Step("reason", "text", "دلیل (اختیاری):", "دلیل", optional=True)],
    resched_preview, resched_commit, allowed=lambda u: access.can(u, "session.reschedule")))


async def makeup_preview(ctx: Ctx, v: dict) -> str:
    k, sess, teacher = await _load(ctx, v)
    async with ctx.app.read() as s:
        if v["mode"] == "end":
            last = await classes.last_active(s, k.id)
            new = classes.next_slot(k, last.start_at if last else sess.start_at)
        else:
            new = _when_dt(v, "date", "time")
        conf = await classes.teacher_conflicts(s, teacher.id if teacher else None, new, sess.duration_min)
    v["_new"] = new.isoformat()
    lines = [cards.class_title(k), f"❌ جلسه لغوشده: {jdt(sess.start_at)}", f"🔁 جبرانی: <b>{jdt(new)}</b>"]
    if conf:
        lines.append(f"⚠️ با {fa_num(len(conf))} جلسه دیگر مدرس تداخل دارد.")
    if not access.direct_schedule_change(ctx.me, teacher.id if teacher else None):
        lines.append(f"\n📮 به‌صورت درخواست برای {cards.name(teacher)} ارسال می‌شود.")
    return "\n".join(lines)


async def makeup_commit(ctx: Ctx, v: dict):
    async with ctx.app.unit(ctx.me.id) as u:
        sess = await u.s.get(Session, int(v["session"]))
        await _guard(u, ctx.me, sess.class_id, "session.makeup")
        k = await u.s.get(Klass, sess.class_id)
        if v["mode"] == "end":
            last = await classes.last_active(u.s, k.id)
            new = classes.next_slot(k, last.start_at if last else sess.start_at)
        else:
            new = _when_dt(v, "date", "time")
        if access.direct_schedule_change(ctx.me, sess.teacher_id):
            await sessions.schedule_makeup(u, sess, new)
            return f"✅ جلسه جبرانی برای {jdt(new)} ثبت و اعلام شد.", [_class_btn(k)]
        req = await requests.create(u, "makeup", sess, new, "")
        return f"📮 درخواست جبرانی #{fa_num(req.id)} برای مدرس ارسال شد.", None


register(Flow(
    "makeup", "🔁 تعیین جلسه جبرانی",
    [Step("class", "pick", "کدام کلاس؟", "کلاس", O.classes_for("session.makeup")),
     Step("session", "pick", "جبرانیِ کدام جلسه لغوشده؟", "جلسه لغوشده", O.sessions_for("cancelled_open")),
     Step("mode", "pick", "زمان جبرانی:", "روش", O.static([("➕ انتهای دوره (اولین نوبت بعد از آخرین جلسه)", "end"),
                                                           ("📅 تعیین زمان مشخص", "set")]), auto_single=False),
     Step("date", "date", "📅 تاریخ جبرانی:", "تاریخ", when=lambda v: v.get("mode") == "set"),
     _time_step("time", "جبرانی", when=lambda v: v.get("mode") == "set")],
    makeup_preview, makeup_commit, allowed=lambda u: access.can(u, "session.makeup")))


async def extra_preview(ctx: Ctx, v: dict) -> str:
    k, _, teacher = await _load(ctx, v)
    return (f"{cards.class_title(k)}\n➕ جلسه اضافه: <b>{jdt(_when_dt(v, 'date', 'time'))}</b>\n👨‍🏫 {cards.name(teacher)}"
            + (f"\n📝 {esc(v['reason'])}" if v.get("reason") not in (None, "-") else ""))


async def extra_commit(ctx: Ctx, v: dict):
    async with ctx.app.unit(ctx.me.id) as u:
        k = await u.s.get(Klass, int(v["class"]))
        await _guard(u, ctx.me, k.id, "session.report" if not ctx.me.has(ADMIN, DEPUTY) else "class.manage")
        await sessions.add_extra(u, k, _when_dt(v, "date", "time"), "" if v.get("reason") in (None, "-") else v["reason"])
    return "✅ جلسه اضافه ثبت و اعلام شد.", None


register(Flow(
    "extra", "➕ افزودن جلسه اضافه",
    [Step("class", "pick", "کدام کلاس؟", "کلاس", O.classes_for("session.report")),
     Step("date", "date", "📅 تاریخ:", "تاریخ"), _time_step("time", "جلسه"),
     Step("reason", "text", "دلیل (اختیاری):", "دلیل", optional=True)],
    extra_preview, extra_commit, allowed=lambda u: access.can(u, "session.report")))


# ------------------------------------------------------------------ academy holiday
async def holiday_preview(ctx: Ctx, v: dict) -> str:
    d = date.fromisoformat(v["date"])
    async with ctx.app.read() as s:
        rows = (await s.execute(select(Session).where(Session.status == "scheduled"))).scalars().all()
        from ..ui.fa import to_local
        n = sum(1 for x in rows if to_local(x.start_at).date() == d)
    mk = {"end": "اضافه به انتهای هر دوره", "later": "بعداً تعیین می‌شود"}[v["makeup"]]
    return (f"🏖 تعطیلی: <b>{jdate(d)}</b>\n📝 {esc(v['reason'])}\n"
            f"❌ {fa_num(n)} جلسه لغو می‌شود (منشأ: آکادمی)\n🔁 جبرانی: {mk}\n\nبه همه گروه‌های کلاس، مدرس‌ها و منتورها اطلاع داده می‌شود.")


async def holiday_commit(ctx: Ctx, v: dict):
    async with ctx.app.unit(ctx.me.id) as u:
        if not access.can(ctx.me, "class.holiday"):
            raise DomainError("دسترسی ندارید.")
        incs = await sessions.holiday(u, date.fromisoformat(v["date"]), v["reason"], v["makeup"])
    return f"✅ تعطیلی اعمال شد: {fa_num(len(incs))} جلسه لغو و اطلاع‌رسانی شد.", None


register(Flow(
    "holiday", "🏖 تعطیلی (لغو همه جلسات یک روز)",
    [Step("date", "date", "📅 کدام روز؟", "تاریخ"),
     Step("reason", "text", "دلیل تعطیلی (در اطلاعیه می‌آید):", "دلیل", min_len=3),
     Step("makeup", "pick", "جبرانی جلسات:", "جبرانی", O.static([("➕ اضافه به انتهای هر دوره", "end"),
                                                                ("⏳ بعداً تعیین می‌شود", "later")]), auto_single=False)],
    holiday_preview, holiday_commit, allowed=lambda u: access.can(u, "class.holiday")))

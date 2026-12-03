"""Flows for communication and administration: messages, announcements, explanations, staff, classes."""
from __future__ import annotations

import logging
import secrets
from datetime import date

from sqlalchemy import select

from ..db.models import Chat, Enrollment, Explanation, Incident, Klass, Session, StaffMessage, Student, User, Verification
from ..llm import tasks
from ..llm.router import LLMError
from ..services import (access, audience, classes, explanations, messaging, personas, prefs, users, verification)
from ..services.catalog import (ADMIN, CATEGORY_LABEL, DELIVERY_LABEL, HEAD, MENTOR, ORIGIN_LABEL, ROLE_LABEL,
                                ROLES, TEACHER, roles_label)
from ..services.sessions import DomainError
from ..ui import cards
from ..ui.fa import WEEKDAYS, esc, fa_num, jdate, jdt, latin, local_now
from . import options as O
from .wizard import Ctx, Flow, Step, register

log = logging.getLogger("flows")
DRAFTS: dict[str, str] = {}


def keep_draft(text: str) -> str:
    key = secrets.token_hex(4)
    DRAFTS[key] = text
    if len(DRAFTS) > 500:
        for k in list(DRAFTS)[:100]:
            DRAFTS.pop(k, None)
    return key


def _opt(v: dict, key: str) -> str:
    return "" if v.get(key) in (None, "-") else str(v[key])


# ------------------------------------------------------------------ staff messages
async def msg_context(ctx: Ctx, v: dict) -> tuple[str, str, User]:
    async with ctx.app.read() as s:
        rec = await s.get(User, int(v["to"]))
        lines = []
        persona = ""
        if O.int_or_none(v.get("class")):
            k = await s.get(Klass, int(v["class"]))
            lines.append(f"Class: {k.title} ({k.code}), category {k.category}, weekdays "
                         f"{', '.join(WEEKDAYS[d] for d in k.weekdays or [])} at {k.start_time}")
            prog = await classes.progress(s, k)
            if prog.get("next"):
                lines.append(f"Next session: #{prog['next'].seq} on {jdt(prog['next'].start_at)}")
        if O.int_or_none(v.get("student")):
            st = await s.get(Student, int(v["student"]))
            lines.append(f"Student: {st.full_name}" + (f", age group {st.age_group}" if st.age_group else ""))
            p = await personas.get(s, "student", st.id, refresh=False)
            if p.tags or p.notes:
                persona = f"tags: {', '.join(p.tags or [])}; notes: " + " | ".join(n["text"] for n in (p.notes or [])[-5:])
        lines.append(f"Today: {jdate(local_now().date(), with_year=True)}")
        return "\n".join(lines), persona, rec


async def msg_prepare(ctx: Ctx, v: dict) -> None:
    v.pop("_clean", None)
    v.pop("_data", None)
    async with ctx.app.read() as s:
        enabled = await prefs.get(s, "llm_rewrite")
    if not (enabled and ctx.app.llm_ready):
        return
    context, persona, rec = await msg_context(ctx, v)
    try:
        data = await tasks.rewrite_message(ctx.app.llm, v["text"], sender_role=roles_label(ctx.me.roles),
                                           recipient_role=roles_label(rec.roles), context=context, persona=persona)
    except (LLMError, ValueError) as e:
        log.warning("rewrite failed: %s", e)
        v["_llm_error"] = True
        return
    v["_clean"] = data.pop("clean_text")
    v["_data"] = data


async def msg_preview(ctx: Ctx, v: dict) -> str:
    async with ctx.app.read() as s:
        rec = await s.get(User, int(v["to"]))
    t = messaging.preview_text(v["text"], v.get("_clean"), v.get("_data"), rec)
    if v.get("_llm_error"):
        t += "\n\n<i>بازنویسی هوشمند الان در دسترس نبود؛ متن خودتان ارسال می‌شود.</i>"
    return t


def msg_confirm(v: dict):
    if v.get("_clean"):
        return [("✨ ارسال نسخه مرتب‌شده", "clean"), ("📄 ارسال متن خودم", "raw")]
    return [("✅ ارسال", "raw")]


async def msg_commit(ctx: Ctx, v: dict):
    cid, sid = O.int_or_none(v.get("class")), O.int_or_none(v.get("student"))
    data = v.get("_data") or {}
    async with ctx.app.unit(ctx.me.id) as u:
        rec = await u.s.get(User, int(v["to"]))
        reply_to = await u.s.get(StaffMessage, int(v["reply"])) if O.int_or_none(v.get("reply")) else None
        await messaging.send(u, rec, v["text"], v.get("_clean"), data, class_id=cid, student_id=sid,
                                   reply_to=reply_to, use_clean=v.get("_confirm") == "clean")
        enr = None
        if cid and sid:
            enr = (await u.s.execute(select(Enrollment).where(Enrollment.class_id == cid,
                                                              Enrollment.student_id == sid))).scalar_one_or_none()
        k = await u.s.get(Klass, cid) if cid else None
        can_announce = bool(k and await access.can_act_on_class(u.s, ctx.me, k.id, "announce.class"))
    rows = []
    for a in data.get("actions") or []:
        t = a.get("type")
        if t in ("prenotify_absence", "prenotify_late") and enr and access.can(ctx.me, "attendance.prenotify"):
            kind = "absent" if t == "prenotify_absence" else "late"
            rows.append([(f"📨 {a.get('label') or 'ثبت اطلاع'}", f"f:prenotify:e={enr.id}.{k.category[0]},k={kind}")])
        elif t == "cancel_session" and cid and access.can(ctx.me, "session.cancel"):
            rows.append([(f"❌ {a.get('label') or 'ثبت لغو جلسه'}", f"f:cancel:c={cid}")])
        elif t == "reschedule_session" and cid and access.can(ctx.me, "session.reschedule"):
            rows.append([(f"🔀 {a.get('label') or 'جابجایی جلسه'}", f"f:resched:c={cid}")])
    if data.get("class_announcement") and can_announce:
        rows.append([("📣 اعلام در گروه کلاس", f"f:announce:t=class,c={cid},d={keep_draft(data['class_announcement'])}")])
    return f"✅ پیام برای {cards.name(rec)} ارسال شد.", rows


register(Flow(
    "msg", "✉️ پیام به همکار",
    [Step("class", "pick", "این پیام درباره کدام کلاس است؟ (اگر کلاس خاصی نیست، رد شوید)", "کلاس",
          O.classes_for("message.send", include_finished=True), optional=True),
     Step("student", "pick", "درباره دانشجوی خاصی است؟ (اختیاری)", "دانشجو", O.students_of_class(), optional=True,
          when=lambda v: O.int_or_none(v.get("class")) is not None),
     Step("to", "pick", "به چه کسی؟", "گیرنده", O.recipients),
     Step("text", "text", "متن پیام را بنویسید (یا ویس بفرستید). لازم نیست مرتب باشد؛ قبل از ارسال، نسخه مرتب‌شده را می‌بینید:",
          "متن", min_len=2)],
    msg_preview, msg_commit, allowed=lambda u: access.can(u, "message.send"), confirm=msg_confirm, prepare=msg_prepare))


# ------------------------------------------------------------------ announcements
async def announce_targets(ctx: Ctx, v: dict) -> list[tuple[str, str]]:
    me = ctx.me
    out = []
    if access.can(me, "announce.class"):
        out.append(("🏫 گروه یک کلاس", "class"))
    if access.can(me, "announce.channel"):
        out += [("📢 کانال رسمی اطلاع‌رسانی", "channel"), ("🏫 همه گروه‌های کلاس‌های فعال", "all_classes"),
                ("👨‍🏫 گروه اساتید", "teachers"), ("🧭 گروه مدیریت", "management")]
    if access.can(me, "announce.team"):
        out.append(("🤝 گروه(های) تیم منتورها", "teams"))
    return out


async def _announce_chats(ctx: Ctx, s, v: dict) -> list[Chat]:
    t = v["target"]
    if t == "class":
        return await audience.chats(s, "class", class_id=int(v["class"]))
    if t == "channel":
        return await audience.chats(s, "announcements")
    if t == "teachers":
        return await audience.chats(s, "teachers")
    if t == "management":
        return await audience.chats(s, "management")
    if t == "teams":
        if access.is_manager(ctx.me):
            return await audience.chats(s, "mentor_team")
        return await audience.chats(s, "mentor_team", team_ids=await access.head_team_ids(s, ctx.me))
    if t == "all_classes":
        active = {k.id for k in (await s.execute(select(Klass).where(Klass.status.in_(("planned", "active"))))).scalars()}
        return [c for c in await audience.chats(s, "class") if c.class_id in active]
    return []


async def announce_prepare(ctx: Ctx, v: dict) -> None:
    v.pop("_polished", None)
    if not ctx.app.llm_ready:
        return
    aud = {"class": "students of one class and their parents", "channel": "public academy channel",
           "all_classes": "students of all classes", "teachers": "teachers", "teams": "mentors",
           "management": "managers"}[v["target"]]
    try:
        v["_polished"] = await tasks.polish_announcement(ctx.app.llm, v["text"], aud)
    except (LLMError, ValueError):
        pass


async def announce_preview(ctx: Ctx, v: dict) -> str:
    async with ctx.app.read() as s:
        chats = await _announce_chats(ctx, s, v)
    lines = [f"🎯 مقصد: {fa_num(len(chats))} گروه/کانال" + ("" if chats else " ⚠️ (هیچ گروه متصلی پیدا نشد)"), "",
             "📄 <b>متن شما:</b>", esc(v["text"])]
    if v.get("_polished") and v["_polished"].strip() != v["text"].strip():
        lines += ["", "✨ <b>نسخه ویرایش‌شده:</b>", esc(v["_polished"])]
    return "\n".join(lines)


def announce_confirm(v: dict):
    if v.get("_polished") and v["_polished"].strip() != v["text"].strip():
        return [("✨ ارسال نسخه ویرایش‌شده", "polished"), ("📄 ارسال متن خودم", "raw")]
    return [("📣 ارسال", "raw")]


async def announce_commit(ctx: Ctx, v: dict):
    text = v["_polished"] if v.get("_confirm") == "polished" else v["text"]
    async with ctx.app.unit(ctx.me.id) as u:
        if v["target"] == "class" and not await access.can_act_on_class(u.s, ctx.me, int(v["class"]), "announce.class"):
            raise DomainError("برای این کلاس اجازه اعلان ندارید.")
        chats = await _announce_chats(ctx, u.s, v)
        if not chats:
            raise DomainError("هیچ گروه یا کانال متصلی برای این مقصد وجود ندارد. اول ربات را به گروه اضافه و متصل کنید.")
        ev = await u.emit("announcement.sent", f"اطلاعیه به {len(chats)} مقصد ({v['target']})",
                          class_id=O.int_or_none(v.get("class")), payload={"target": v["target"], "text": text[:500]})
        sign = f"\n\n— {esc(ctx.me.full_name)}" if v["target"] in ("teachers", "teams", "management") else ""
        await u.to_chats(ev, chats, f"📣 {esc(text)}{sign}")
    return f"✅ اطلاعیه در صف ارسال به {fa_num(len(chats))} مقصد قرار گرفت.", None


async def _draft_text(ctx: Ctx, v: dict, text: str):
    return True, text, esc(text[:80])


register(Flow(
    "announce", "📣 ارسال اطلاعیه",
    [Step("target", "pick", "اطلاعیه کجا ارسال شود؟", "مقصد", announce_targets),
     Step("class", "pick", "کدام کلاس؟", "کلاس", O.classes_for("announce.class"), when=lambda v: v.get("target") == "class"),
     Step("text", "text", "متن اطلاعیه را بنویسید:", "متن", min_len=5)],
    announce_preview, announce_commit, allowed=lambda u: access.can(u, "announce.class") or access.can(u, "announce.team"),
    confirm=announce_confirm, prepare=announce_prepare))


# ------------------------------------------------------------------ explanations
async def askexp_preview(ctx: Ctx, v: dict) -> str:
    async with ctx.app.read() as s:
        t = await s.get(User, int(v["to"]))
        k = await s.get(Klass, int(v["class"])) if O.int_or_none(v.get("class")) else None
    return (f"📝 درخواست توضیح از {cards.name(t, with_role=True)}" + (f"\n{cards.class_title(k)}" if k else "")
            + f"\n\n❓ {esc(v['question'])}")


async def askexp_commit(ctx: Ctx, v: dict):
    async with ctx.app.unit(ctx.me.id) as u:
        t = await u.s.get(User, int(v["to"]))
        inc = await u.s.get(Incident, int(v["inc"])) if O.int_or_none(v.get("inc")) else None
        ex = await explanations.request(u, t, v["question"], incident=inc, class_id=O.int_or_none(v.get("class")))
    return f"✅ درخواست توضیح #{fa_num(ex.id)} برای {cards.name(t)} ارسال شد. پاسخ را برایتان می‌فرستم.", None


register(Flow(
    "askexp", "📝 درخواست توضیح",
    [Step("to", "pick", "از چه کسی توضیح می‌خواهید؟", "از", O.users_with(scoped=True)),
     Step("class", "pick", "درباره کدام کلاس؟ (اختیاری)", "کلاس", O.classes_for("explain.request", True), optional=True,
          when=lambda v: not O.int_or_none(v.get("inc"))),
     Step("question", "text", "سؤال یا موضوع را بنویسید:", "موضوع", min_len=5)],
    askexp_preview, askexp_commit, allowed=lambda u: access.can(u, "explain.request")))


async def exans_prepare(ctx: Ctx, v: dict) -> None:
    v.pop("_clean", None)
    if not ctx.app.llm_ready:
        return
    async with ctx.app.read() as s:
        ex = await s.get(Explanation, int(v["ex"]))
    try:
        v["_clean"] = await tasks.clean_explanation(ctx.app.llm, ex.question, v["text"])
    except (LLMError, ValueError):
        pass


async def exans_preview(ctx: Ctx, v: dict) -> str:
    async with ctx.app.read() as s:
        ex = await s.get(Explanation, int(v["ex"]))
    t = f"❓ {esc(ex.question) if ex.requester_id else ex.question}\n\n🗨 <b>پاسخ شما:</b>\n{esc(v['text'])}"
    if v.get("_clean"):
        t += f"\n\n✨ <b>نسخه مرتب‌شده برای مدیریت:</b>\n{esc(v['_clean'])}"
    return t


async def exans_commit(ctx: Ctx, v: dict):
    async with ctx.app.unit(ctx.me.id) as u:
        ex = await u.s.get(Explanation, int(v["ex"]))
        if ex.target_id != ctx.me.id:
            raise DomainError("این درخواست برای شما نیست.")
        if ex.status != "open":
            raise DomainError("به این درخواست قبلاً پاسخ داده شده یا بسته شده است.")
        await explanations.answer(u, ex, v["text"], v.get("_clean"))
    return "✅ پاسخ شما ثبت و ارسال شد.", None


async def exans_prompt(ctx: Ctx, v: dict) -> str:
    async with ctx.app.read() as s:
        ex = await s.get(Explanation, int(v["ex"]))
    q = esc(ex.question) if ex.requester_id else ex.question
    return f"❓ {q}\n\n✍️ پاسخ خود را بنویسید (یا ویس بفرستید):"


register(Flow(
    "exans", "💬 پاسخ به درخواست توضیح",
    [Step("text", "text", exans_prompt, "پاسخ", min_len=3)],
    exans_preview, exans_commit, prepare=exans_prepare))


async def vnote_preview(ctx: Ctx, v: dict) -> str:
    return f"📝 توضیح شما برای پاسخ صحت‌سنجی:\n{esc(v['text'])}"


async def vnote_commit(ctx: Ctx, v: dict):
    async with ctx.app.unit(ctx.me.id) as u:
        ver = await u.s.get(Verification, int(v["vid"]))
        if ver.verifier_id != ctx.me.id:
            raise DomainError("این مورد برای شما نیست.")
        ver.note = v["text"][:1000]
        inc = await u.s.get(Incident, ver.incident_id)
        await u.emit("incident.note", f"توضیح پاسخ‌دهنده صحت‌سنجی پرونده #{inc.id}", incident_id=inc.id,
                     class_id=inc.class_id, session_id=inc.session_id, chain_id=inc.chain_id,
                     payload={"verification": ver.id})
    return "✅ توضیح ثبت شد.", None


register(Flow("vnote", "📝 توضیح پاسخ صحت‌سنجی",
              [Step("text", "text", "توضیح کوتاه بنویسید:", "توضیح", min_len=3)], vnote_preview, vnote_commit))


async def resolve_preview(ctx: Ctx, v: dict) -> str:
    async with ctx.app.read() as s:
        inc = await s.get(Incident, int(v["inc"]))
    return f"{cards.incident_head(inc)}\n\n⚖️ تصمیم: <b>{ORIGIN_LABEL.get(v['val'], 'بستن پرونده')}</b>" + (
        f"\n📝 {esc(v['note'])}" if _opt(v, "note") else "")


async def resolve_commit(ctx: Ctx, v: dict):
    async with ctx.app.unit(ctx.me.id) as u:
        inc = await u.s.get(Incident, int(v["inc"]))
        if not access.can(ctx.me, "incident.resolve") or (inc.class_id and not await access.can_see_class(u.s, ctx.me, inc.class_id)):
            raise DomainError("اجازه رسیدگی به این پرونده را ندارید.")
        if inc.status in ("resolved", "dismissed"):
            raise DomainError("این پرونده قبلاً بسته شده است.")
        await verification.resolve(u, inc, v["val"], _opt(v, "note"))
    return f"✅ پرونده #{fa_num(v['inc'])} بسته شد و به افراد مرتبط اطلاع داده شد.", None


register(Flow("resolve", "⚖️ رسیدگی به پرونده",
              [Step("note", "text", "توضیح تصمیم (اختیاری):", "توضیح", optional=True)],
              resolve_preview, resolve_commit, allowed=lambda u: access.can(u, "incident.resolve")))


async def note_preview(ctx: Ctx, v: dict) -> str:
    async with ctx.app.read() as s:
        name = await personas.entity_name(s, v["kind"], int(v["id"]))
    return f"🧠 یادداشت برای {esc(name)}:\n{esc(v['text'])}"


async def note_commit(ctx: Ctx, v: dict):
    async with ctx.app.unit(ctx.me.id) as u:
        await personas.add_note(u, v["kind"], int(v["id"]), v["text"])
    return "✅ یادداشت در پرسونا ثبت شد.", None


register(Flow("note", "🗒 یادداشت پرسونا",
              [Step("text", "text", "یادداشت (نکته ماندگار؛ مثل علاقه‌ها، نقاط ضعف، توافق‌ها):", "یادداشت", min_len=3)],
              note_preview, note_commit, allowed=lambda u: access.can(u, "persona.note")))


# ------------------------------------------------------------------ staff accounts / teams
async def role_options(ctx: Ctx, v: dict) -> list[tuple[str, str]]:
    roles = [r for r in ROLES if ctx.me.has(ADMIN) or r != ADMIN]
    return [(ROLE_LABEL[r], r) for r in roles]


async def phone_ok(ctx: Ctx, v: dict, text: str):
    p = users.norm_phone(text)
    if not p or len(p) < 8:
        return False, None, "شماره معتبر نیست."
    return True, p, fa_num(text)


async def newuser_preview(ctx: Ctx, v: dict) -> str:
    roles = v.get("roles") or []
    return (f"👤 {esc(v['name'])}\n🎭 نقش: {roles_label(roles)}"
            + (f"\n📱 {fa_num(v['phone'])}" if _opt(v, "phone") else "")
            + "\n\nبعد از ثبت، یک لینک دعوت یک‌بارمصرف می‌سازم که برای فرد بفرستید. اگر شماره را وارد کنید، "
              "فرد می‌تواند با «اشتراک شماره» هم وارد شود.")


async def newuser_commit(ctx: Ctx, v: dict):
    async with ctx.app.unit(ctx.me.id) as u:
        if not access.can(ctx.me, "users.manage") or (ADMIN in v["roles"] and not ctx.me.has(ADMIN)):
            raise DomainError("دسترسی ندارید.")
        user = await users.create_user(u, v["name"], v["roles"], _opt(v, "phone") or None,
                                       O.int_or_none(v.get("team")))
        code, uid = user.invite_code, user.id
    link = f"https://t.me/{ctx.app.bot_username}?start=inv_{code}" if ctx.app.bot_username else f"/start inv_{code}"
    return (f"✅ حساب {esc(v['name'])} ساخته شد.\n\n🔗 لینک ورود (۱۴ روز اعتبار):\n<code>{link}</code>\n\n"
            "این لینک را برای فرد بفرستید؛ با زدن آن، حسابش به تلگرامش وصل می‌شود.", [[("👤 کارت کاربر", f"us:{uid}")]])


register(Flow(
    "newuser", "👤 افزودن عضو کادر",
    [Step("roles", "multi", "نقش‌ها را انتخاب کنید (چندتایی ممکن است):", "نقش", role_options),
     Step("name", "text", "نام و نام خانوادگی:", "نام", min_len=3),
     Step("phone", "text", "شماره موبایل (اختیاری):", "موبایل", optional=True, validate=phone_ok),
     Step("team", "pick", "عضو کدام تیم منتورها است؟ (اختیاری)", "تیم", O.teams(), optional=True,
          when=lambda v: MENTOR in (v.get("roles") or []))],
    newuser_preview, newuser_commit, allowed=lambda u: access.can(u, "users.manage")))


async def newteam_preview(ctx: Ctx, v: dict) -> str:
    async with ctx.app.read() as s:
        h = await s.get(User, int(v["head"])) if O.int_or_none(v.get("head")) else None
    return f"🤝 تیم: <b>{esc(v['name'])}</b>\n🧑‍✈️ سرگروه: {cards.name(h)}"


async def newteam_commit(ctx: Ctx, v: dict):
    async with ctx.app.unit(ctx.me.id) as u:
        h = await u.s.get(User, int(v["head"])) if O.int_or_none(v.get("head")) else None
        t = await users.create_team(u, v["name"], h)
    return f"✅ تیم «{esc(t.name)}» ساخته شد. برای افزودن منتور، از کارت هر منتور «تیم» را انتخاب کنید.", None


register(Flow(
    "newteam", "🤝 ساخت تیم منتورها",
    [Step("name", "text", "نام تیم:", "نام", min_len=2),
     Step("head", "pick", "سرگروه این تیم:", "سرگروه", O.users_with(HEAD, exclude_self=False), optional=True)],
    newteam_preview, newteam_commit, allowed=lambda u: access.can(u, "users.manage")))


# ------------------------------------------------------------------ classes
CATS = [(f"{v}", k) for k, v in CATEGORY_LABEL.items()]
DELIV = [(v, k) for k, v in DELIVERY_LABEL.items()]
WD = [(w, str(i)) for i, w in enumerate(WEEKDAYS)]


async def code_ok(ctx: Ctx, v: dict, text: str):
    code = latin(text).strip().upper().replace(" ", "-")
    async with ctx.app.read() as s:
        if (await s.execute(select(Klass.id).where(Klass.code == code))).first():
            return False, None, "این کد قبلاً استفاده شده."
    return True, code, esc(code)


def _class_data(v: dict) -> dict:
    from ..ingest.classes_csv import auto_code
    days = sorted(int(x) for x in v["days"])
    code = _opt(v, "code") or auto_code(v["title"], days, v["time"], v.get("teacher"))
    return {"code": code, "title": v["title"], "category": v["cat"], "delivery": v["deliv"], "weekdays": days,
            "start_time": v["time"], "duration_min": int(v["dur"]), "start_date": date.fromisoformat(v["sdate"]),
            "planned_sessions": int(v["count"]), "source": "manual"}


async def newclass_preview(ctx: Ctx, v: dict) -> str:
    data = _class_data(v)
    k = Klass(**data)
    times = classes.build_timeline(k)
    async with ctx.app.read() as s:
        t = await s.get(User, int(v["teacher"])) if O.int_or_none(v.get("teacher")) else None
        m = await s.get(User, int(v["mentor"])) if O.int_or_none(v.get("mentor")) else None
    card = cards.class_card(k, t, [m] if m else [], None)
    if times:
        card += f"\n\n🗓 {fa_num(len(times))} جلسه: از {jdt(times[0])} تا {jdt(times[-1])}"
    card += "\n\nپس از ثبت، کارت کلاس به مدرس، منتور، گروه اساتید، گروه تیم و (طبق تنظیمات) کانال رسمی ارسال می‌شود."
    return card


async def newclass_commit(ctx: Ctx, v: dict):
    async with ctx.app.unit(ctx.me.id) as u:
        if not access.can(ctx.me, "class.manage"):
            raise DomainError("دسترسی ندارید.")
        t = await u.s.get(User, int(v["teacher"])) if O.int_or_none(v.get("teacher")) else None
        m = await u.s.get(User, int(v["mentor"])) if O.int_or_none(v.get("mentor")) else None
        k = await classes.create_class(u, _class_data(v), t, m)
        kid = k.id
    return "✅ کلاس ثبت شد و اطلاع‌رسانی انجام شد.", [[("📚 مشاهده کلاس", f"cl:{kid}")]]


register(Flow(
    "newclass", "🆕 ثبت کلاس جدید",
    [Step("title", "text", "عنوان کلاس/دوره:", "عنوان", min_len=2),
     Step("code", "text", "کد کلاس (اختیاری؛ اگر رد شوید خودکار ساخته می‌شود):", "کد", optional=True, validate=code_ok),
     Step("cat", "pick", "نوع کلاس:", "نوع", O.static(CATS), auto_single=False),
     Step("deliv", "pick", "نحوه برگزاری:", "برگزاری", O.static(DELIV), auto_single=False),
     Step("days", "multi", "روزهای برگزاری:", "روزها", O.static(WD), per_row=3),
     Step("time", "time", "ساعت شروع کلاس:", "ساعت"),
     Step("dur", "number", "مدت هر جلسه (دقیقه):", "مدت", quick=[(fa_num(x), str(x)) for x in (60, 75, 90, 120)]),
     Step("sdate", "date", "تاریخ اولین جلسه (یا اولین هفته):", "شروع"),
     Step("count", "number", "تعداد جلسات:", "جلسات", quick=[(fa_num(x), str(x)) for x in (4, 8, 12, 16, 24)]),
     Step("teacher", "pick", "مدرس:", "مدرس", O.users_with(TEACHER, exclude_self=False), optional=True),
     Step("mentor", "pick", "منتور کلاس (اختیاری):", "منتور", O.users_with(MENTOR, exclude_self=False), optional=True)],
    newclass_preview, newclass_commit, allowed=lambda u: access.can(u, "class.manage")))


FIELDS = [("روزهای برگزاری", "weekdays"), ("ساعت شروع", "start_time"), ("مدت جلسه (دقیقه)", "duration_min"),
          ("تعداد جلسات", "planned_sessions"), ("عنوان", "title"), ("محل برگزاری", "office"), ("رده سنی", "age_group"),
          ("ظرفیت", "capacity")]


async def field_value_ok(ctx: Ctx, v: dict, text: str):
    from ..ui.fa import parse_int, parse_time, parse_weekdays
    f = v["field"]
    if f == "weekdays":
        d = parse_weekdays(text)
        return (True, d, "، ".join(WEEKDAYS[i] for i in d)) if d else (False, None, "روزها را متوجه نشدم (مثلاً «شنبه و دوشنبه»).")
    if f == "start_time":
        t = parse_time(text if ":" in text else f"ساعت {text}")
        return (True, t.strftime("%H:%M"), fa_num(t.strftime("%H:%M"))) if t else (False, None, "ساعت نامعتبر است.")
    if f in ("duration_min", "planned_sessions", "capacity"):
        n = parse_int(text)
        return (True, n, fa_num(n)) if n and n > 0 else (False, None, "یک عدد بنویسید.")
    return True, text.strip(), esc(text.strip()[:60])


async def editclass_preview(ctx: Ctx, v: dict) -> str:
    async with ctx.app.read() as s:
        k = await s.get(Klass, int(v["class"]))
    label = dict((b, a) for a, b in FIELDS)[v["field"]]
    t = f"{cards.class_title(k)}\n✏️ {label}: <b>{esc(v['value']) if not isinstance(v['value'], list) else '، '.join(WEEKDAYS[i] for i in v['value'])}</b>"
    if v["field"] in ("weekdays", "start_time", "duration_min", "planned_sessions"):
        t += "\n\n⚠️ جلسات آینده‌ای که هنوز برگزار نشده‌اند بر اساس برنامه جدید بازسازی و به همه اطلاع داده می‌شود."
    return t


async def editclass_commit(ctx: Ctx, v: dict):
    async with ctx.app.unit(ctx.me.id) as u:
        if not access.can(ctx.me, "class.manage"):
            raise DomainError("دسترسی ندارید.")
        k = await u.s.get(Klass, int(v["class"]))
        changed = await classes.update_class(u, k, {v["field"]: v["value"]})
    return ("✅ تغییر ثبت شد." if changed else "تغییری لازم نبود."), [[("📚 مشاهده کلاس", f"cl:{v['class']}")]]


register(Flow(
    "editclass", "✏️ ویرایش کلاس",
    [Step("class", "pick", "کدام کلاس؟", "کلاس", O.classes_for("class.manage", True)),
     Step("field", "pick", "چه چیزی تغییر کند؟", "مورد", O.static(FIELDS), auto_single=False),
     Step("value", "text", "مقدار جدید را بنویسید:", "مقدار جدید", validate=field_value_ok)],
    editclass_preview, editclass_commit, allowed=lambda u: access.can(u, "class.manage")))


async def _handover_facts(ctx: Ctx, s, k: Klass | None, st: Student | None) -> dict:
    from ..services import reports
    facts: dict = {}
    if k:
        facts["class"] = {"title": k.title, "category": k.category, **(await personas.class_metrics(s, k.id))}
        facts["recent_events"] = [e.summary for e in await reports.events_for(s, class_id=k.id, limit=15)]
    if st:
        p = await personas.get(s, "student", st.id)
        facts["student"] = {"name": st.full_name, "metrics": p.metrics, "tags": p.tags,
                            "notes": [n["text"] for n in (p.notes or [])[-8:]]}
        facts["student_events"] = [e.summary for e in await reports.events_for(s, student_id=st.id, limit=15)]
    return facts


async def chteacher_prepare(ctx: Ctx, v: dict) -> None:
    v.pop("_handover", None)
    if not ctx.app.llm_ready:
        return
    async with ctx.app.read() as s:
        k = await s.get(Klass, int(v["class"]))
        facts = await _handover_facts(ctx, s, k, None)
    try:
        v["_handover"] = await tasks.handover(ctx.app.llm, "a class (new teacher)", facts)
    except (LLMError, ValueError):
        pass


async def chteacher_preview(ctx: Ctx, v: dict) -> str:
    async with ctx.app.read() as s:
        k = await s.get(Klass, int(v["class"]))
        old = await audience.class_teacher(s, k.id)
        new = await s.get(User, int(v["teacher"]))
        sess = await s.get(Session, int(v["from"])) if O.int_or_none(v.get("from")) else None
    t = (f"{cards.class_title(k)}\n🔄 مدرس: {cards.name(old)} ⬅️ <b>{cards.name(new)}</b>\n"
         f"{classes.session_from_text(sess)}" + (f"\n📝 {esc(v['reason'])}" if _opt(v, "reason") else ""))
    if v.get("_handover"):
        t += "\n\n📋 <b>خلاصه تحویل برای مدرس جدید:</b>\n" + "\n".join(f"• {esc(x)}" for x in v["_handover"])
    t += "\n\nبه گروه کلاس، مدرس قبلی و جدید، منتورها، سرگروه و گروه‌های هماهنگی اطلاع داده می‌شود."
    return t


async def chteacher_commit(ctx: Ctx, v: dict):
    async with ctx.app.unit(ctx.me.id) as u:
        if not access.can(ctx.me, "staff.teacher"):
            raise DomainError("دسترسی ندارید.")
        k = await u.s.get(Klass, int(v["class"]))
        new = await u.s.get(User, int(v["teacher"]))
        sess = await u.s.get(Session, int(v["from"])) if O.int_or_none(v.get("from")) else None
        handover = "\n".join(f"• {esc(x)}" for x in v.get("_handover") or []) or None
        await classes.change_teacher(u, k, new, sess, _opt(v, "reason"), handover)
    return "✅ مدرس کلاس تغییر کرد و اطلاع‌رسانی انجام شد.", [[("📚 مشاهده کلاس", f"cl:{v['class']}")]]


register(Flow(
    "chteacher", "🔄 تغییر مدرس کلاس",
    [Step("class", "pick", "کدام کلاس؟", "کلاس", O.classes_for("staff.teacher")),
     Step("teacher", "pick", "مدرس جدید:", "مدرس جدید", O.users_with(TEACHER, exclude_self=False)),
     Step("from", "pick", "از کدام جلسه؟ (رد شوید = از همین حالا)", "از جلسه", O.sessions_for("upcoming"), optional=True),
     Step("reason", "text", "دلیل (اختیاری):", "دلیل", optional=True)],
    chteacher_preview, chteacher_commit, allowed=lambda u: access.can(u, "staff.teacher"), prepare=chteacher_prepare))


async def chmentor_prepare(ctx: Ctx, v: dict) -> None:
    v.pop("_handover", None)
    if not ctx.app.llm_ready:
        return
    async with ctx.app.read() as s:
        e = await s.get(Enrollment, O.int_or_none(v["enr"]))
        facts = await _handover_facts(ctx, s, await s.get(Klass, e.class_id), await s.get(Student, e.student_id))
    try:
        v["_handover"] = await tasks.handover(ctx.app.llm, "a student (new mentor)", facts)
    except (LLMError, ValueError):
        pass


async def chmentor_preview(ctx: Ctx, v: dict) -> str:
    async with ctx.app.read() as s:
        e = await s.get(Enrollment, O.int_or_none(v["enr"]))
        st = await s.get(Student, e.student_id)
        k = await s.get(Klass, e.class_id)
        old = await s.get(User, e.mentor_id) if e.mentor_id else None
        new = await s.get(User, int(v["mentor"]))
    t = (f"🎓 {cards.name(st)} · {cards.class_line(k)}\n🔄 منتور: {cards.name(old)} ⬅️ <b>{cards.name(new)}</b>"
         + (f"\n📝 {esc(v['reason'])}" if _opt(v, "reason") else ""))
    if v.get("_handover"):
        t += "\n\n📋 <b>خلاصه تحویل:</b>\n" + "\n".join(f"• {esc(x)}" for x in v["_handover"])
    return t


async def chmentor_commit(ctx: Ctx, v: dict):
    async with ctx.app.unit(ctx.me.id) as u:
        e = await u.s.get(Enrollment, O.int_or_none(v["enr"]))
        if not await access.can_act_on_class(u.s, ctx.me, e.class_id, "staff.mentor"):
            raise DomainError("دسترسی ندارید.")
        new = await u.s.get(User, int(v["mentor"]))
        handover = "\n".join(f"• {esc(x)}" for x in v.get("_handover") or []) or None
        await classes.change_mentor(u, e, new, _opt(v, "reason"), handover)
    return "✅ منتور دانشجو تغییر کرد و اطلاع‌رسانی انجام شد.", None


register(Flow(
    "chmentor", "🔄 تغییر منتور دانشجو",
    [Step("enr", "pick", "کدام دانشجو؟", "دانشجو", O.enrollments_in_scope()),
     Step("mentor", "pick", "منتور جدید:", "منتور جدید", O.users_with(MENTOR, exclude_self=False)),
     Step("reason", "text", "دلیل (اختیاری):", "دلیل", optional=True)],
    chmentor_preview, chmentor_commit, allowed=lambda u: access.can(u, "staff.mentor"), prepare=chmentor_prepare))


async def enroll_preview(ctx: Ctx, v: dict) -> str:
    async with ctx.app.read() as s:
        k = await s.get(Klass, int(v["class"]))
        m = await s.get(User, int(v["mentor"])) if O.int_or_none(v.get("mentor")) else None
        existing = (await s.execute(select(Student).where(Student.full_name == v["student"].strip()))).scalars().first()
    return (f"🧾 ثبت‌نام <b>{esc(v['student'])}</b>{' (دانشجوی موجود)' if existing else ' (دانشجوی جدید)'}\n"
            f"{cards.class_title(k)}\n🤝 منتور: {cards.name(m)}\n🏷 نوع ثبت‌نام: {CATEGORY_LABEL.get(v['reg'], v['reg'])}"
            + (f"\n📱 {fa_num(v['phone'])}" if _opt(v, "phone") else ""))


async def enroll_commit(ctx: Ctx, v: dict):
    async with ctx.app.unit(ctx.me.id) as u:
        if not await access.can_act_on_class(u.s, ctx.me, int(v["class"]), "enroll"):
            raise DomainError("دسترسی ندارید.")
        k = await u.s.get(Klass, int(v["class"]))
        st, _ = await classes.find_or_create_student(u.s, v["student"], _opt(v, "phone") or None)
        m = await u.s.get(User, int(v["mentor"])) if O.int_or_none(v.get("mentor")) else None
        await classes.enroll(u, k, st, m, v["reg"])
        sid = st.id
    return "✅ ثبت‌نام انجام شد.", [[("🎓 پرونده دانشجو", f"st:{sid}")]]


async def reg_types(ctx: Ctx, v: dict) -> list[tuple[str, str]]:
    async with ctx.app.read() as s:
        k = await s.get(Klass, int(v["class"]))
    first = [(CATEGORY_LABEL[k.category] + " (نوع کلاس)", k.category)]
    return first + [(lbl, key) for key, lbl in CATEGORY_LABEL.items() if key != k.category]


register(Flow(
    "enroll", "🧾 ثبت‌نام دانشجو در کلاس",
    [Step("class", "pick", "کدام کلاس؟", "کلاس", O.classes_for("enroll")),
     Step("student", "text", "نام و نام خانوادگی دانشجو:", "دانشجو", min_len=3),
     Step("phone", "text", "شماره تماس (اختیاری):", "تلفن", optional=True, validate=phone_ok),
     Step("mentor", "pick", "منتور دانشجو:", "منتور", O.users_with(MENTOR, exclude_self=False), optional=True),
     Step("reg", "pick", "نوع ثبت‌نام:", "نوع ثبت‌نام", reg_types, auto_single=False)],
    enroll_preview, enroll_commit, allowed=lambda u: access.can(u, "enroll")))


async def classmentor_preview(ctx: Ctx, v: dict) -> str:
    async with ctx.app.read() as s:
        k = await s.get(Klass, int(v["class"]))
        m = await s.get(User, int(v["mentor"]))
    return f"{cards.class_title(k)}\n🤝 منتور کلاس: <b>{cards.name(m)}</b>"


async def classmentor_commit(ctx: Ctx, v: dict):
    async with ctx.app.unit(ctx.me.id) as u:
        if not await access.can_act_on_class(u.s, ctx.me, int(v["class"]), "staff.mentor"):
            raise DomainError("دسترسی ندارید.")
        await classes.set_class_mentor(u, await u.s.get(Klass, int(v["class"])), await u.s.get(User, int(v["mentor"])))
    return "✅ منتور کلاس تعیین شد.", None


register(Flow(
    "classmentor", "🤝 تعیین منتور کلاس",
    [Step("class", "pick", "کدام کلاس؟", "کلاس", O.classes_for("staff.mentor")),
     Step("mentor", "pick", "منتور:", "منتور", O.users_with(MENTOR, exclude_self=False))],
    classmentor_preview, classmentor_commit, allowed=lambda u: access.can(u, "staff.mentor")))

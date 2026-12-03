"""Entry points, navigation between screens and the one-tap answers that arrive with notifications."""
from __future__ import annotations

import logging

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import (CallbackQuery, KeyboardButton, Message, ReplyKeyboardMarkup, ReplyKeyboardRemove)
from sqlalchemy import select

from ...db.models import (Attendance, ChangeRequest, Enrollment, Incident, Klass, Session, StaffMessage, Student, Team,
                          User, Verification)
from ...llm import tasks
from ...llm.router import LLMError
from ...services import access, audience, personas, requests, sessions, users, verification
from ...services.catalog import HEAD, MENTOR, roles_label
from ...services.sessions import DomainError
from ...ui import cards
from ...ui.fa import esc, fa_num, jdt
from .. import screens
from ..common import open_flow, parse_prefill, present, safe_answer
from ..kb import Rows

log = logging.getLogger("main")
router = Router(name="main")
NOT_MEMBER = ("👋 سلام! این ربات مخصوص کادر آکادمی (مدرس، منتور، سرگروه، معاون و مدیر) است.\n\n"
              "اگر لینک دعوت دارید، روی همان لینک بزنید. اگر مدیر برایتان حساب ساخته، شماره موبایلتان را با دکمه "
              "زیر بفرستید تا حساب وصل شود.")


def contact_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="📱 ارسال شماره موبایل", request_contact=True)]],
                               resize_keyboard=True, one_time_keyboard=True)


async def welcome(app, me: User) -> str:
    """First message after an account is linked: who they are and what is already assigned to them."""
    lines = [f"🎉 خوش آمدید <b>{esc(me.full_name)}</b>!", f"حساب شما با نقش «{roles_label(me.roles)}» فعال شد."]
    async with app.read() as s:
        ks = await access.visible_classes(s, me, include_finished=False)
        n_students = 0
        if me.has(MENTOR, HEAD):
            n_students = len((await s.execute(select(Enrollment).where(Enrollment.mentor_id == me.id,
                                                                      Enrollment.status == "active"))).scalars().all())
    if ks and not access.is_manager(me):
        lines.append("")
        lines.append("📚 <b>کلاس‌های شما</b>")
        lines += [f"• {cards.class_line(k)}" for k in ks[:15]]
    if n_students:
        lines.append(f"🎓 {fa_num(n_students)} دانشجو به شما سپرده شده است.")
    lines.append("\nاز این به بعد یادآوری جلسات، اطلاع لغو و جابجایی و کارهایی که از شما خواسته می‌شود همین‌جا می‌آید.")
    return "\n".join(lines)


async def send_home(app, me: User, target: Message | CallbackQuery) -> None:
    text, rows = await screens.home(app, me)
    await present(target, text, rows)


# ------------------------------------------------------------------ /start, sign-in
@router.message(CommandStart(), F.chat.type == "private")
async def cmd_start(m: Message, command: CommandObject, state: FSMContext, app, me: User | None):
    await state.clear()
    arg = (command.args or "").strip()
    if arg.startswith("inv_"):
        code = arg[4:]
        if me is not None:
            await m.answer(f"✅ شما قبلاً با حساب <b>{esc(me.full_name)}</b> وارد شده‌اید.")
            await send_home(app, me, m)
            return
        async with app.unit(None, "menu") as u:
            user = await users.by_invite(u.s, code)
            if user is None or not user.active:
                await m.answer("⚠️ این لینک دعوت معتبر نیست یا منقضی شده. از مدیر لینک جدید بخواهید.")
                return
            await users.link(u, user, m.from_user.id, m.from_user.username, "invite")
            uid = user.id
        async with app.read() as s:
            me = await s.get(User, uid)
        await m.answer(await welcome(app, me), reply_markup=ReplyKeyboardRemove())
        await send_home(app, me, m)
        return
    if me is None:
        await m.answer(NOT_MEMBER, reply_markup=contact_kb())
        return
    await send_home(app, me, m)


@router.message(F.contact, F.chat.type == "private")
async def on_contact(m: Message, app, me: User | None):
    if me is not None:
        await m.answer("✅ حساب شما از قبل وصل است.", reply_markup=ReplyKeyboardRemove())
        return
    if m.contact.user_id != m.from_user.id:
        await m.answer("لطفاً شماره خودتان را با همان دکمه بفرستید.", reply_markup=contact_kb())
        return
    async with app.unit(None, "menu") as u:
        user = await users.by_phone(u.s, m.contact.phone_number)
        if user is not None and user.active:
            await users.link(u, user, m.from_user.id, m.from_user.username, "phone")
            uid = user.id
        else:
            uid = None
            name = " ".join(x for x in (m.from_user.first_name, m.from_user.last_name) if x)
            ev = await u.emit("user.join_request", f"درخواست عضویت: {name} ({users.norm_phone(m.contact.phone_number)})",
                              payload={"tg_id": m.from_user.id, "username": m.from_user.username,
                                       "phone": users.norm_phone(m.contact.phone_number), "name": name})
            text = (f"🙋 <b>درخواست عضویت در ربات</b>\n👤 {esc(name)}"
                    + (f" (@{esc(m.from_user.username)})" if m.from_user.username else "")
                    + f"\n📱 {fa_num(users.norm_phone(m.contact.phone_number) or '')}\n"
                    "اگر از کادر آکادمی است، از «👤 کادر و تیم‌ها ← افزودن عضو» با همین شماره حساب بسازید؛ "
                    "با ارسال دوباره شماره، خودکار وصل می‌شود.")
            await u.to_users(ev, await audience.managers(u.s), text, [[("➕ افزودن عضو", "f:newuser")]], "managers")
    if uid is None:
        await m.answer("حسابی با این شماره پیدا نشد. درخواست شما برای مدیر ارسال شد؛ بعد از ساخت حساب، "
                       "دوباره /start را بزنید و شماره را بفرستید.", reply_markup=ReplyKeyboardRemove())
        return
    async with app.read() as s:
        me = await s.get(User, uid)
    await m.answer(await welcome(app, me), reply_markup=ReplyKeyboardRemove())
    await send_home(app, me, m)


@router.message(Command("menu", "home"), F.chat.type == "private")
async def cmd_menu(m: Message, state: FSMContext, app, me: User | None):
    await state.clear()
    if me is None:
        await m.answer(NOT_MEMBER, reply_markup=contact_kb())
        return
    await send_home(app, me, m)


@router.message(Command("cancel"), F.chat.type == "private")
async def cmd_cancel(m: Message, state: FSMContext, app, me: User | None):
    await state.clear()
    await m.answer("✖️ لغو شد.", reply_markup=ReplyKeyboardRemove())
    if me is not None:
        await send_home(app, me, m)


@router.message(Command("help"), F.chat.type == "private")
async def cmd_help(m: Message, me: User | None):
    await m.answer(screens.HELP if me else NOT_MEMBER, reply_markup=None if me else contact_kb())


@router.message(Command("today"), F.chat.type == "private")
async def cmd_today(m: Message, state: FSMContext, app, me: User | None):
    await state.clear()
    if me is None:
        await m.answer(NOT_MEMBER, reply_markup=contact_kb())
        return
    await present(m, *await screens.today_screen(app, me))


@router.message(Command("tasks"), F.chat.type == "private")
async def cmd_tasks(m: Message, state: FSMContext, app, me: User | None):
    await state.clear()
    if me is None:
        await m.answer(NOT_MEMBER, reply_markup=contact_kb())
        return
    await present(m, *await screens.tasks_screen(app, me))


# ------------------------------------------------------------------ guard for every button
async def _need(call: CallbackQuery, me: User | None) -> bool:
    if me is None:
        await safe_answer(call, "ابتدا در گفتگوی خصوصی با ربات /start بزنید.", alert=True)
        return False
    return True


# ------------------------------------------------------------------ menus
@router.callback_query(F.data.startswith("m:"))
async def cb_menu(call: CallbackQuery, state: FSMContext, app, me: User | None):
    if not await _need(call, me):
        return
    parts = call.data.split(":")
    key = parts[1]
    if key == "home":
        await state.clear()
        await send_home(app, me, call)
    elif key == "tasks":
        await present(call, *await screens.tasks_screen(app, me))
    elif key == "today":
        await present(call, *await screens.today_screen(app, me))
    elif key == "cls":
        flt = parts[2] if len(parts) > 2 else "all"
        page = int(parts[3]) if len(parts) > 3 else 0
        await present(call, *await screens.classes_screen(app, me, flt, page))
    elif key == "ev":
        await present(call, *screens.events_menu(me))
    elif key == "msg":
        await present(call, *screens.messages_menu(me))
    elif key == "stu":
        await present(call, *await screens.my_students_screen(app, me))
    elif key == "team":
        await present(call, *await team_screen(app, me))
    elif key == "help":
        await present(call, screens.HELP, [screens.BACK_HOME])
    else:
        await safe_answer(call)


async def team_screen(app, me: User):
    async with app.read() as s:
        team_ids = await access.head_team_ids(s, me) if not access.is_manager(me) else None
        q = select(Team).order_by(Team.name)
        if team_ids is not None:
            q = q.where(Team.id.in_(team_ids or {-1}))
        teams = (await s.execute(q)).scalars().all()
        rows: Rows = []
        lines = ["🤝 <b>تیم من</b>" if team_ids is not None else "🤝 <b>تیم‌های منتورها</b>"]
        for t in teams:
            members = (await s.execute(select(User).where(User.team_id == t.id, User.active.is_(True))
                                       .order_by(User.full_name))).scalars().all()
            lines.append(f"\n<b>{esc(t.name)}</b> ({fa_num(len(members))} نفر)")
            for u in members:
                n = (await s.execute(select(Enrollment).where(Enrollment.mentor_id == u.id,
                                                              Enrollment.status == "active"))).scalars().all()
                lines.append(f"• {cards.name(u)} · 🎓 {fa_num(len(n))}")
                rows.append([(f"{cards.name(u)}"[:60], f"us:{u.id}")])
        if not teams:
            lines.append("\nتیمی به شما سپرده نشده.")
    rows.append(screens.BACK_HOME)
    return "\n".join(lines), rows[:40]


# ------------------------------------------------------------------ cards
@router.callback_query(F.data.regexp(r"^(cl|cs|cst|ch|se|st|sh|us|uh|in|ich|pc):"))
async def cb_cards(call: CallbackQuery, app, me: User | None):
    if not await _need(call, me):
        return
    p = call.data.split(":")
    kind = p[0]
    try:
        if kind == "cl":
            scr = await screens.class_screen(app, me, int(p[1]))
        elif kind == "cs":
            scr = await screens.sessions_screen(app, me, int(p[1]), int(p[2]) if len(p) > 2 else 0)
        elif kind == "cst":
            scr = await screens.students_screen(app, me, int(p[1]))
        elif kind == "ch":
            scr = await screens.history_screen(app, me, class_id=int(p[1]), page=int(p[2]) if len(p) > 2 else 0)
        elif kind == "se":
            scr = await screens.session_screen(app, me, int(p[1]))
        elif kind == "st":
            scr = await screens.student_screen(app, me, int(p[1]))
        elif kind == "sh":
            async with app.read() as s:
                allowed = await access.visible_student_ids(s, me)
            if allowed is not None and int(p[1]) not in allowed:
                scr = ("⛔️ دسترسی ندارید.", [screens.BACK_HOME])
            else:
                scr = await screens.history_screen(app, me, student_id=int(p[1]), page=int(p[2]) if len(p) > 2 else 0)
        elif kind == "us":
            scr = await screens.user_screen(app, me, int(p[1]))
        elif kind == "uh":
            if not access.can(me, "reports") and int(p[1]) != me.id:
                scr = ("⛔️ دسترسی ندارید.", [screens.BACK_HOME])
            else:
                scr = await screens.history_screen(app, me, user_id=int(p[1]), page=int(p[2]) if len(p) > 2 else 0)
        elif kind == "in":
            scr = await screens.incident_screen(app, me, int(p[1]))
        elif kind == "ich":
            scr = await screens.chain_screen(app, me, int(p[1]))
        else:  # pc:<kind>:<id>
            if not await _persona_allowed(app, me, p[1], int(p[2])):
                scr = ("⛔️ دسترسی ندارید.", [screens.BACK_HOME])
            else:
                scr = await screens.persona_screen(app, me, p[1], int(p[2]))
    except (ValueError, IndexError):
        await safe_answer(call)
        return
    await present(call, *scr)


async def _persona_allowed(app, me: User, kind: str, entity_id: int) -> bool:
    if kind not in ("student", "teacher", "mentor", "class") or not access.can(me, "persona.view"):
        return False
    async with app.read() as s:
        if kind == "class":
            return await access.can_see_class(s, me, entity_id)
        if kind == "student":
            allowed = await access.visible_student_ids(s, me)
            return allowed is None or entity_id in allowed
        if entity_id == me.id:
            return True
        if not access.can(me, "reports"):
            return False
        ids = await access.scoped_user_ids(s, me)
        return ids is None or entity_id in ids


@router.callback_query(F.data.startswith("pa:"))
async def cb_analyze(call: CallbackQuery, app, me: User | None):
    """Model analysis of a persona: facts come from the database; the model only summarises them."""
    if not await _need(call, me):
        return
    _, kind, sid = call.data.split(":")
    eid = int(sid)
    if not await _persona_allowed(app, me, kind, eid):
        await safe_answer(call, "دسترسی ندارید.", alert=True)
        return
    if not app.llm_ready:
        await safe_answer(call, "مدل زبانی تنظیم نشده؛ تحلیل هوشمند در دسترس نیست.", alert=True)
        return
    await safe_answer(call, "⏳ در حال تحلیل…")
    async with app.read() as s:
        name = await personas.entity_name(s, kind, eid)
        p = await personas.get(s, kind, eid)
        await s.commit()
        facts = {"metrics": p.metrics, "tags": p.tags, "notes": [n["text"] for n in (p.notes or [])[-12:]]}
        if kind == "student":
            from ...services.reports import events_for
            evs = await events_for(s, student_id=eid, limit=25)
            facts["recent_events"] = [f"{jdt(e.ts)}: {e.summary}" for e in evs]
    try:
        result = await tasks.analyze(app.llm, personas.ENTITY_LABEL.get(kind, kind), name, facts)
    except (LLMError, ValueError) as e:
        log.warning("analysis failed: %s", e)
        await call.message.answer("⚠️ تحلیل هوشمند الان ممکن نشد؛ کمی بعد دوباره امتحان کنید.")
        return
    async with app.unit(me.id) as u:
        per = await personas.get(u.s, kind, eid, refresh=False)
        from ...ui.fa import utcnow
        per.ai_summary = result
        per.ai_at = utcnow()
        await u.emit("persona.analyzed", f"تحلیل هوشمند {personas.ENTITY_LABEL.get(kind, kind)} {name}",
                     class_id=eid if kind == "class" else None, student_id=eid if kind == "student" else None,
                     subject_user_id=eid if kind in ("teacher", "mentor") else None)
    await call.message.answer(f"🧠 <b>{esc(name)}</b>\n\n" + screens.render_ai(result))


# ------------------------------------------------------------------ flows from buttons
@router.callback_query(F.data.startswith("f:"))
async def cb_flow(call: CallbackQuery, state: FSMContext, app, me: User | None, bot: Bot):
    if not await _need(call, me):
        return
    parts = call.data.split(":", 2)
    flow_id = parts[1]
    raw = parse_prefill(parts[2]) if len(parts) > 2 else {}
    await open_flow(app, me, bot, state, flow_id, raw, call)


@router.callback_query(F.data.startswith("ss:"))
async def cb_session_quick(call: CallbackQuery, state: FSMContext, app, me: User | None, bot: Bot):
    """One-tap answers on session reminders: started / delayed / held / not held / student did not come."""
    if not await _need(call, me):
        return
    _, sid, action = call.data.split(":")
    if action == "start":
        try:
            async with app.unit(me.id) as u:
                sess = await u.s.get(Session, int(sid))
                if not await access.can_act_on_class(u.s, me, sess.class_id, "session.report"):
                    raise DomainError("این کار برای این کلاس در دسترسی شما نیست.")
                if sess.status != "scheduled":
                    raise DomainError("وضعیت این جلسه قبلاً ثبت شده است.")
                await sessions.mark_started(u, sess)
        except DomainError as e:
            await safe_answer(call, str(e), alert=True)
            return
        await present(call, "▶️ شروع جلسه ثبت شد. بعد از کلاس، حضور و غیاب را ثبت کنید.",
                      [[("✅ پایان کلاس و حضور و غیاب", f"f:held:s={sid}")], screens.BACK_HOME])
        return
    flows = {"held": ("held", {}), "cancel": ("cancel", {}), "delay": ("delay", {}),
             "noshow": ("cancel", {"origin": "student", "noshow": "1"})}
    if action not in flows:
        await safe_answer(call)
        return
    flow_id, extra = flows[action]
    await open_flow(app, me, bot, state, flow_id, {"session": sid, **extra}, call)


# ------------------------------------------------------------------ blind verification
@router.callback_query(F.data.startswith("vq:"))
async def cb_verify_question(call: CallbackQuery, app, me: User | None):
    if not await _need(call, me):
        return
    vid = int(call.data.split(":")[1])
    async with app.read() as s:
        v = await s.get(Verification, vid)
        if v is None or v.verifier_id != me.id:
            await safe_answer(call, "این مورد برای شما نیست.", alert=True)
            return
        inc = await s.get(Incident, v.incident_id)
        k = await s.get(Klass, inc.class_id)
        sess = await s.get(Session, inc.session_id)
    if v.status != "pending":
        await present(call, "✅ به این صحت‌سنجی قبلاً پاسخ داده‌اید.", [screens.BACK_HOME])
        return
    await present(call, verification.question_text(inc, k, sess), verification.answer_buttons(vid))


@router.callback_query(F.data.startswith("vf:"))
async def cb_verify_answer(call: CallbackQuery, app, me: User | None):
    if not await _need(call, me):
        return
    _, vid, value = call.data.split(":")
    if value not in verification.ANSWERS:
        await safe_answer(call)
        return
    async with app.unit(me.id) as u:
        v = await u.s.get(Verification, int(vid))
        if v is None or v.verifier_id != me.id:
            await safe_answer(call, "این مورد برای شما نیست.", alert=True)
            return
        res = await verification.answer(u, v, value)
    if res == "already":
        await safe_answer(call, "به این مورد قبلاً پاسخ داده‌اید.", alert=True)
        return
    from ...services.catalog import ORIGIN_LABEL
    await present(call, f"✅ پاسخ شما ثبت شد: <b>{ORIGIN_LABEL.get(value, value)}</b>\nممنون 🙏 پاسخ شما محرمانه می‌ماند.",
                  [[("📝 افزودن توضیح کوتاه", f"f:vnote:v={vid}")], screens.BACK_HOME])


# ------------------------------------------------------------------ mentor follow-up of an unnotified absence
async def _att_for_mentor(s, me: User, att_id: int):
    att = await s.get(Attendance, att_id)
    if att is None:
        return None, None, None, None
    sess = await s.get(Session, att.session_id)
    e = (await s.execute(select(Enrollment).where(Enrollment.class_id == sess.class_id,
                                                  Enrollment.student_id == att.student_id))).scalar_one_or_none()
    ok = (e is not None and e.mentor_id == me.id) or access.is_manager(me)
    if not ok and me.has(HEAD):
        allowed = await access.visible_student_ids(s, me)
        ok = allowed is None or att.student_id in allowed
    if not ok:
        return None, None, None, None
    return att, sess, await s.get(Klass, sess.class_id), await s.get(Student, att.student_id)


@router.callback_query(F.data.startswith("abv:"))
async def cb_absence_view(call: CallbackQuery, app, me: User | None):
    if not await _need(call, me):
        return
    async with app.read() as s:
        att, sess, k, st = await _att_for_mentor(s, me, int(call.data.split(":")[1]))
    if att is None:
        await safe_answer(call, "این مورد برای شما نیست.", alert=True)
        return
    text = (f"🚷 <b>غیبت بدون اطلاع</b>\n🎓 {cards.name(st)}\n{cards.class_title(k)}\n🗓 {cards.session_label(sess)}\n\n"
            "از این غیبت خبر داشتید؟")
    rows = [[("✅ خبر داشتم (ثبت نکرده بودم)", f"ab:{att.id}:knew")],
            [("📞 خبر نداشتم؛ پیگیری می‌کنم", f"ab:{att.id}:followed")],
            [("❔ خبر نداشتم؛ هنوز پاسخی نگرفتم", f"ab:{att.id}:unknown")], screens.BACK_HOME]
    await present(call, text, rows)


@router.callback_query(F.data.startswith("ab:"))
async def cb_absence_ack(call: CallbackQuery, app, me: User | None):
    if not await _need(call, me):
        return
    _, aid, ack = call.data.split(":")
    if ack not in ("knew", "followed", "unknown"):
        await safe_answer(call)
        return
    async with app.unit(me.id) as u:
        att, sess, k, st = await _att_for_mentor(u.s, me, int(aid))
        if att is None:
            await safe_answer(call, "این مورد برای شما نیست.", alert=True)
            return
        if att.mentor_ack:
            await safe_answer(call, "قبلاً ثبت شده است.", alert=True)
            return
        await sessions.mentor_ack(u, att, ack)
        teacher = await u.s.get(User, sess.teacher_id) if sess.teacher_id else None
    rows: Rows = [[("🎓 پرونده دانشجو", f"st:{st.id}")]]
    if teacher:
        rows.append([("✉️ پیام به مدرس", f"f:msg:c={k.id},st={st.id},u={teacher.id}")])
    rows.append(screens.BACK_HOME)
    done = {"knew": "✅ ثبت شد که از غیبت خبر داشتید.", "followed": "📞 ثبت شد؛ نتیجه پیگیری را با پیام یا یادداشت ثبت کنید.",
            "unknown": "❔ ثبت شد."}[ack]
    await present(call, done, rows)


# ------------------------------------------------------------------ explanations, change requests, incidents
@router.callback_query(F.data.startswith("ex:"))
async def cb_explanation(call: CallbackQuery, state: FSMContext, app, me: User | None, bot: Bot):
    if not await _need(call, me):
        return
    from ...db.models import Explanation
    eid = int(call.data.split(":")[1])
    async with app.read() as s:
        ex = await s.get(Explanation, eid)
    if ex is None or ex.target_id != me.id:
        await safe_answer(call, "این درخواست برای شما نیست.", alert=True)
        return
    if ex.status != "open":
        await safe_answer(call, "به این درخواست قبلاً پاسخ داده شده یا بسته شده است.", alert=True)
        return
    await open_flow(app, me, bot, state, "exans", {"ex": str(eid)}, call)


@router.callback_query(F.data.startswith("rqv:"))
async def cb_request_view(call: CallbackQuery, app, me: User | None):
    if not await _need(call, me):
        return
    async with app.read() as s:
        req = await s.get(ChangeRequest, int(call.data.split(":")[1]))
        if req is None or (req.approver_id != me.id and not access.is_manager(me)):
            await safe_answer(call, "این درخواست برای شما نیست.", alert=True)
            return
        k = await s.get(Klass, req.class_id)
        sess = await s.get(Session, req.session_id) if req.session_id else None
        who = await s.get(User, req.requester_id)
    from datetime import datetime
    new = datetime.fromisoformat(req.data["new_start"])
    text = (f"📮 <b>درخواست {'جابجایی' if req.kind == 'reschedule' else 'جلسه جبرانی'}</b> #{fa_num(req.id)}\n"
            f"{cards.class_title(k)}\n👤 از: {cards.name(who, with_role=True)}\n"
            + (f"🗓 جلسه: {cards.session_label(sess)}\n" if sess else "")
            + f"⏭ زمان پیشنهادی: <b>{jdt(new)}</b>"
            + (f"\n📝 {esc(req.data.get('reason'))}" if req.data.get("reason") else ""))
    rows: Rows = []
    if req.status == "pending":
        rows.append([("👍 تأیید", f"rq:{req.id}:y"), ("👎 رد", f"rq:{req.id}:n")])
    else:
        text += f"\n\nوضعیت: {'تأیید شده' if req.status == 'approved' else 'رد شده'}"
    rows.append(screens.BACK_HOME)
    await present(call, text, rows)


@router.callback_query(F.data.startswith("rq:"))
async def cb_request_decide(call: CallbackQuery, app, me: User | None):
    if not await _need(call, me):
        return
    _, rid, yn = call.data.split(":")
    try:
        async with app.unit(me.id) as u:
            req = await u.s.get(ChangeRequest, int(rid))
            if req is None or (req.approver_id != me.id and not access.is_manager(me)):
                await safe_answer(call, "این درخواست برای شما نیست.", alert=True)
                return
            res = await requests.decide(u, req, yn == "y")
    except DomainError as e:
        await safe_answer(call, str(e), alert=True)
        return
    if res == "already":
        await safe_answer(call, "این درخواست قبلاً بررسی شده است.", alert=True)
        return
    await present(call, "👍 تأیید شد و اعمال و اطلاع‌رسانی شد." if yn == "y" else "👎 رد شد و به درخواست‌دهنده اطلاع داده شد.",
                  [screens.BACK_HOME])


@router.callback_query(F.data.startswith("rs:"))
async def cb_resolve(call: CallbackQuery, state: FSMContext, app, me: User | None, bot: Bot):
    if not await _need(call, me):
        return
    if not access.can(me, "incident.resolve"):
        await safe_answer(call, "دسترسی ندارید.", alert=True)
        return
    _, inc_id, val = call.data.split(":")
    if val not in ("held", "student", "teacher", "academy", "dismiss"):
        await safe_answer(call)
        return
    await open_flow(app, me, bot, state, "resolve", {"inc": inc_id, "val": val}, call)


@router.callback_query(F.data.startswith("rv:"))
async def cb_reask(call: CallbackQuery, app, me: User | None):
    """rv:<incident> shows whom to ask again; rv:<incident>:<user id|all> asks them privately."""
    if not await _need(call, me):
        return
    p = call.data.split(":")
    try:
        inc_id = int(p[1])
    except (ValueError, IndexError):
        await safe_answer(call)
        return
    if len(p) == 2:
        await safe_answer(call)
        await present(call, *await screens.reask_screen(app, me, inc_id))
        return
    if not access.can(me, "incident.resolve"):
        await safe_answer(call, "دسترسی ندارید.", alert=True)
        return
    async with app.unit(me.id, "bot") as u:
        inc = await u.s.get(Incident, inc_id)
        if inc is None or (inc.class_id and not await access.can_see_class(u.s, me, inc.class_id)):
            await safe_answer(call, "پرونده پیدا نشد.", alert=True)
            return
        sess = await u.s.get(Session, inc.session_id) if inc.session_id else None
        k = await u.s.get(Klass, inc.class_id) if inc.class_id else None
        if sess is None or k is None:
            await safe_answer(call, "این پرونده جلسه مشخصی ندارد.", alert=True)
            return
        parties = await verification.parties_of(u.s, k, sess)
        ids = [x.id for x, _ in parties] if p[2] == "all" else [int(p[2])] if p[2].isdigit() else []
        asked = await verification.reask(u, inc, ids)
        names = [x.full_name for x, _ in parties if x.id in {v.verifier_id for v in asked}]
    if not asked:
        await safe_answer(call, "از این نفر قبلاً پرسیده شده و هنوز جواب نداده.", alert=True)
        return
    await safe_answer(call, "پرسیده شد")
    text, rows = await screens.reask_screen(app, me, inc_id)
    await present(call, f"✅ سؤال محرمانه برای {esc('، '.join(names))} فرستاده شد. جوابشان در همین پرونده می‌آید.\n\n"
                  + text, rows)


# ------------------------------------------------------------------ staff messages
@router.callback_query(F.data.startswith("mr:"))
async def cb_msg_reply(call: CallbackQuery, state: FSMContext, app, me: User | None, bot: Bot):
    if not await _need(call, me):
        return
    async with app.read() as s:
        msg = await s.get(StaffMessage, int(call.data.split(":")[1]))
    if msg is None or msg.recipient_id != me.id:
        await safe_answer(call, "این پیام برای شما نیست.", alert=True)
        return
    raw = {"to": str(msg.sender_id), "reply": str(msg.id), "class": str(msg.class_id) if msg.class_id else "-",
           "student": str(msg.student_id) if msg.student_id else "-"}
    await open_flow(app, me, bot, state, "msg", raw, call)


@router.callback_query(F.data.startswith("mo:"))
async def cb_msg_original(call: CallbackQuery, app, me: User | None):
    if not await _need(call, me):
        return
    async with app.read() as s:
        msg = await s.get(StaffMessage, int(call.data.split(":")[1]))
        if msg is None or (me.id not in (msg.recipient_id, msg.sender_id) and not access.is_manager(me)):
            await safe_answer(call, "دسترسی ندارید.", alert=True)
            return
        sender = await s.get(User, msg.sender_id)
        if msg.read_at is None and msg.recipient_id == me.id:
            from ...ui.fa import utcnow
            msg.read_at = utcnow()
            await s.commit()
    await safe_answer(call)
    await call.message.answer(f"📄 <b>متن اصلی پیام {cards.name(sender)}</b>\n\n{esc(msg.raw_text)}",
                              reply_markup=None)


# ------------------------------------------------------------------ noop
@router.callback_query(F.data == "noop")
async def cb_noop(call: CallbackQuery):
    await safe_answer(call)



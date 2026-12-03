"""Blind multi-party verification (اثبات‌گیری).

When a session is reported cancelled (or not reported at all), the teacher, the mentor(s) and the head
mentor are each asked privately what happened. Nobody sees another party's answer. When every party has
answered (or the time is up) the answers are compared:
  * at least two known answers and all equal  -> confirmed, origin is fixed
  * answers differ                             -> disputed, explanations are requested, managers decide
  * fewer than two known answers               -> unverified, managers decide
"""
from __future__ import annotations

from collections import Counter
from datetime import timedelta

from sqlalchemy import select

from ..db.models import Event, Incident, Klass, Session, User, Verification
from ..ui import cards
from ..ui.fa import esc, fa_num, jdt, utcnow
from . import audience, explanations, prefs
from .catalog import HEAD, MENTOR, ORIGIN_ICON, ORIGIN_LABEL, ROLE_LABEL, TEACHER
from .unit import Unit

ANSWERS = ("held", "student", "teacher", "academy", "unknown")


def answer_buttons(vid: int) -> list[list[tuple[str, str]]]:
    return [
        [("✅ برگزار شد", f"vf:{vid}:held")],
        [("🎓 لغو از طرف دانشجو", f"vf:{vid}:student")],
        [("👨‍🏫 لغو از طرف مدرس", f"vf:{vid}:teacher")],
        [("🏛 لغو از طرف آکادمی", f"vf:{vid}:academy")],
        [("❔ اطلاعی ندارم", f"vf:{vid}:unknown")],
    ]


def question_text(inc: Incident, k: Klass, sess: Session, again: bool = False) -> str:
    intro = ("برای این جلسه «عدم برگزاری» ثبت شده است." if inc.kind == "cancellation"
             else "برای این جلسه هیچ گزارشی ثبت نشده است.")
    if again:
        intro += ("\nمدیریت خواسته دوباره بررسی شود. اگر لازم است، اول از خود دانشجو یا مدرس بپرسید و بعد "
                  "جواب بدهید.")
    return (f"🔎 <b>صحت‌سنجی محرمانه</b> (پرونده #{fa_num(inc.id)})\n{cards.class_title(k)}\n"
            f"🗓 {cards.session_label(sess)}\n\n{intro}\n"
            "لطفاً فقط بر اساس اطلاع خودتان پاسخ دهید. پاسخ شما برای دیگران نمایش داده نمی‌شود.\n"
            "این جلسه چه شد؟")


async def _parties(u: Unit, k: Klass, sess: Session, include_teacher: bool = True) -> list[tuple[User, str]]:
    return await parties_of(u.s, k, sess, include_teacher)


async def parties_of(s, k: Klass, sess: Session, include_teacher: bool = True) -> list[tuple[User, str]]:
    """Who is asked about a session: its teacher, the class mentors and the head mentors."""
    out: list[tuple[User, str]] = []
    if include_teacher:
        teacher = await s.get(User, sess.teacher_id) if sess.teacher_id else await audience.class_teacher(s, k.id)
        if teacher:
            out.append((teacher, TEACHER))
    mentors = await audience.class_mentors(s, k.id)
    for m in mentors[:3]:
        if all(m.id != x.id for x, _ in out):
            out.append((m, MENTOR))
    for h in (await audience.class_heads(s, k))[:2]:
        if all(h.id != x.id for x, _ in out):
            out.append((h, HEAD))
    return out


async def start(u: Unit, inc: Incident, sess: Session, k: Klass, claimed: str | None, parent: Event | None = None,
                include_teacher: bool = True) -> list[Verification]:
    s = u.s
    parties = await _parties(u, k, sess, include_teacher)
    created: list[Verification] = []
    reporter = u.actor
    if reporter is not None and claimed:
        role = next((r for p, r in parties if p.id == reporter.id), None)
        v = Verification(incident_id=inc.id, verifier_id=reporter.id, verifier_role=role or (u.actor_role or ""),
                         status="answered", answer=claimed, is_reporter=True, answered_at=utcnow())
        s.add(v)
        created.append(v)
    for user, role in parties:
        if reporter is not None and user.id == reporter.id:
            continue
        v = Verification(incident_id=inc.id, verifier_id=user.id, verifier_role=role)
        s.add(v)
        created.append(v)
    await s.flush()
    inc.status = "verifying"
    ev = await u.emit("verification.requested", f"صحت‌سنجی پرونده #{inc.id} از {len(created)} نفر",
                      class_id=k.id, session_id=sess.id, incident_id=inc.id, parent=parent,
                      payload={"parties": [{"user": v.verifier_id, "role": v.verifier_role, "reporter": v.is_reporter}
                                           for v in created]})
    pending = [v for v in created if v.status == "pending"]
    for v in pending:
        user = await s.get(User, v.verifier_id)
        await u.to_user(ev, user, question_text(inc, k, sess), answer_buttons(v.id), f"verify_{v.verifier_role}",
                        allow_actor=True)
    if not pending:
        await evaluate(u, inc, final=True, parent=ev)
    return created


async def reask(u: Unit, inc: Incident, user_ids: list[int]) -> list[Verification]:
    """A manager asks again, privately, about a case that already exists (for example a cancellation that a mentor
    should confirm with the student). Earlier answers stay on record; each person's newest answer counts."""
    s = u.s
    sess = await s.get(Session, inc.session_id) if inc.session_id else None
    k = await s.get(Klass, inc.class_id) if inc.class_id else None
    if sess is None or k is None:
        return []
    parties = {p.id: (p, role) for p, role in await parties_of(s, k, sess)}
    pending = {v.verifier_id for v in (await s.execute(select(Verification).where(
        Verification.incident_id == inc.id, Verification.status == "pending"))).scalars()}
    created: list[Verification] = []
    for uid in user_ids:
        if uid not in parties or uid in pending:
            continue
        v = Verification(incident_id=inc.id, verifier_id=uid, verifier_role=parties[uid][1])
        s.add(v)
        created.append(v)
    if not created:
        return []
    await s.flush()
    inc.status = "verifying"
    ev = await u.emit("verification.requested", f"پرسش دوباره درباره پرونده #{inc.id} از {len(created)} نفر",
                      class_id=k.id, session_id=sess.id, incident_id=inc.id, chain_id=inc.chain_id,
                      payload={"again": True, "parties": [{"user": v.verifier_id, "role": v.verifier_role} for v in created]})
    for v in created:
        await u.to_user(ev, parties[v.verifier_id][0], question_text(inc, k, sess, again=True), answer_buttons(v.id),
                        f"verify_{v.verifier_role}", allow_actor=True)
    return created


async def answer(u: Unit, v: Verification, value: str, note: str = "") -> str:
    if value not in ANSWERS:
        raise ValueError(value)
    if v.status != "pending":
        return "already"
    v.status = "answered"
    v.answer = value
    v.note = note or None
    v.answered_at = utcnow()
    inc = await u.s.get(Incident, v.incident_id)
    ev = await u.emit("verification.answered", f"پاسخ صحت‌سنجی پرونده #{inc.id} از {ROLE_LABEL.get(v.verifier_role, v.verifier_role)}",
                      class_id=inc.class_id, session_id=inc.session_id, incident_id=inc.id, chain_id=inc.chain_id,
                      payload={"verification": v.id, "answer": value, "role": v.verifier_role,
                               "minutes": int((v.answered_at - v.asked_at).total_seconds() // 60)})
    return await evaluate(u, inc, parent=ev)


async def evaluate(u: Unit, inc: Incident, final: bool = False, parent: Event | None = None) -> str:
    s = u.s
    vs = list((await s.execute(select(Verification).where(Verification.incident_id == inc.id))).scalars().all())
    if any(v.status == "pending" for v in vs) and not final:
        return "waiting"
    if inc.status not in ("verifying", "open"):
        return inc.status
    newest: dict[int, Verification] = {}
    for v in sorted(vs, key=lambda x: x.id):
        if v.status == "answered":
            newest[v.verifier_id] = v
    known = [v for v in newest.values() if v.answer and v.answer != "unknown"]
    values = Counter(v.answer for v in known)
    k = await s.get(Klass, inc.class_id) if inc.class_id else None
    table = await answers_table(u.s, vs)
    common = dict(class_id=inc.class_id, session_id=inc.session_id, incident_id=inc.id, chain_id=inc.chain_id,
                  parent=parent)
    if len(known) >= 2 and len(values) == 1:
        value = known[0].answer
        inc.status = "confirmed"
        inc.verified_origin = value
        ev = await u.emit("verification.consensus", f"پرونده #{inc.id}: همه پاسخ‌ها «{ORIGIN_LABEL.get(value, value)}»",
                          payload={"value": value, "answers": len(known)}, **common)
        await apply_outcome(u, inc, value, ev)
        text = (f"🤝 <b>صحت‌سنجی هم‌نظر</b>\n{cards.incident_head(inc)}\n\n{table}")
        await u.to_chats(ev, await audience.chats(s, "management"), text, [[("📂 پرونده", f"in:{inc.id}")]])
        return "confirmed"
    if len(values) > 1:
        inc.status = "disputed"
        majority, count = values.most_common(1)[0]
        tie = list(values.values()).count(count) > 1
        ev = await u.emit("verification.mismatch", f"مغایرت در پاسخ‌های پرونده #{inc.id}",
                          payload={"answers": {str(v.verifier_id): v.answer for v in known}, "tie": tie}, **common)
        for v in known:
            if tie or v.answer != majority:
                target = await s.get(User, v.verifier_id)
                q = (f"در صحت‌سنجی {esc(inc.title)}، پاسخ شما «{ORIGIN_LABEL.get(v.answer, v.answer)}» بود و با پاسخ "
                     "سایر افراد هم‌خوان نیست. لطفاً توضیح دهید دقیقاً چه اتفاقی افتاد و از چه راهی مطلع شدید.")
                await explanations.request(u, target, q, incident=inc, parent=ev, auto=True)
        text = f"⚠️ <b>مغایرت در صحت‌سنجی</b>\n{cards.incident_head(inc)}\n\n{table}\n\nاز افراد مغایر توضیح خواسته شد."
        buttons = resolve_buttons(inc.id)
        await u.to_chats(ev, await audience.chats(s, "management"), text, buttons)
        await _notify_deciders(u, ev, inc, k, text, buttons)
        return "disputed"
    inc.status = "unverified"
    ev = await u.emit("verification.insufficient", f"پاسخ کافی برای پرونده #{inc.id} نیامد",
                      payload={"known": len(known)}, **common)
    text = f"❔ <b>صحت‌سنجی ناتمام</b>\n{cards.incident_head(inc)}\n\n{table}\n\nپاسخ کافی نیامد؛ لطفاً تصمیم بگیرید."
    buttons = resolve_buttons(inc.id)
    await u.to_chats(ev, await audience.chats(s, "management"), text, buttons)
    await _notify_deciders(u, ev, inc, k, text, buttons)
    return "unverified"


async def _notify_deciders(u: Unit, ev: Event, inc: Incident, k: Klass | None, text: str, buttons) -> None:
    s = u.s
    if k is not None:
        await u.to_users(ev, await audience.class_heads(s, k), text, buttons, "head")
    if await prefs.get(s, "managers_dm"):
        await u.to_users(ev, await audience.managers(s), text, buttons, "manager")


def resolve_buttons(inc_id: int):
    return [
        [("🎓 منشأ: دانشجو", f"rs:{inc_id}:student"), ("👨‍🏫 منشأ: مدرس", f"rs:{inc_id}:teacher")],
        [("🏛 منشأ: آکادمی", f"rs:{inc_id}:academy"), ("✅ جلسه برگزار شده", f"rs:{inc_id}:held")],
        [("📂 جزئیات و تاریخچه", f"in:{inc_id}")],
    ]


async def answers_table(s, vs: list[Verification]) -> str:
    lines = []
    for v in vs:
        user = await s.get(User, v.verifier_id)
        role = ROLE_LABEL.get(v.verifier_role, v.verifier_role)
        if v.status == "answered":
            ans = f"{ORIGIN_ICON.get(v.answer, '')} {ORIGIN_LABEL.get(v.answer, v.answer)}"
        elif v.status == "expired":
            ans = "⌛️ بی‌پاسخ"
        else:
            ans = "⏳ منتظر پاسخ"
        tag = " (ثبت‌کننده)" if v.is_reporter else ""
        when = f" · {jdt(v.answered_at, with_weekday=False)}" if v.answered_at else ""
        lines.append(f"• {role}: {cards.name(user)}{tag} ← {ans}{when}")
        if v.note:
            lines.append(f"   📝 {esc(v.note)}")
    return "\n".join(lines)


async def apply_outcome(u: Unit, inc: Incident, value: str, ev: Event) -> None:
    """Write the verified result back to the session."""
    from . import sessions as sess_svc
    s = u.s
    sess = await s.get(Session, inc.session_id) if inc.session_id else None
    if sess is None:
        return
    if inc.kind == "cancellation":
        if value == "held":
            sess.cancel_origin_verified = None
        else:
            sess.cancel_origin_verified = value
    elif inc.kind == "not_reported":
        if value == "held":
            if sess.status != "held":
                sess.status = "held"
                sess.reported_at = utcnow()
                sess.not_reported = True
        elif value in ("student", "teacher", "academy") and sess.status != "cancelled":
            await sess_svc.cancel_session(u, sess, value, "ثبت بر اساس صحت‌سنجی (گزارش نشده بود)", "later",
                                          parent=ev, verify=False)


async def resolve(u: Unit, inc: Incident, value: str, note: str = "") -> Event:
    inc.status = "resolved" if value != "dismiss" else "dismissed"
    if value != "dismiss":
        inc.verified_origin = value
    inc.resolution = note or (f"تصمیم نهایی: {ORIGIN_LABEL.get(value, value)}" if value != "dismiss" else "بسته شد")
    inc.resolved_by = u.actor_id
    inc.closed_at = utcnow()
    ev = await u.emit("incident.resolved", f"پرونده #{inc.id} رسیدگی شد: {ORIGIN_LABEL.get(value, value)}",
                      class_id=inc.class_id, session_id=inc.session_id, incident_id=inc.id, chain_id=inc.chain_id,
                      payload={"value": value, "note": note})
    if value != "dismiss":
        await apply_outcome(u, inc, value, ev)
    vs = (await u.s.execute(select(Verification).where(Verification.incident_id == inc.id))).scalars().all()
    text = (f"✔️ <b>پرونده #{fa_num(inc.id)} بسته شد</b>\n{esc(inc.title)}\n"
            f"نتیجه: <b>{ORIGIN_LABEL.get(value, 'بدون نتیجه') if value != 'dismiss' else 'بسته شد'}</b>")
    if note:
        text += f"\n📝 {esc(note)}"
    for v in vs:
        await u.to_user(ev, await u.s.get(User, v.verifier_id), text, None, "verifier")
    await u.to_chats(ev, await audience.chats(u.s, "management"), text)
    return ev


async def expire_due(u: Unit) -> int:
    cutoff = utcnow() - timedelta(hours=u.settings.verify_timeout_hours)
    rows = await u.s.execute(select(Verification).where(Verification.status == "pending", Verification.asked_at < cutoff))
    touched: dict[int, Incident] = {}
    n = 0
    for v in rows.scalars().all():
        v.status = "expired"
        inc = await u.s.get(Incident, v.incident_id)
        await u.emit("verification.expired", f"صحت‌سنجی پرونده #{inc.id} توسط {ROLE_LABEL.get(v.verifier_role, '')} بی‌پاسخ ماند",
                     class_id=inc.class_id, session_id=inc.session_id, incident_id=inc.id, chain_id=inc.chain_id,
                     subject_user_id=v.verifier_id, payload={"verification": v.id})
        touched[inc.id] = inc
        n += 1
    for inc in touched.values():
        await evaluate(u, inc, final=True)
    return n

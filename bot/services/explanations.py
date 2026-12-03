"""Requests for explanation (درخواست توضیح) between staff, linked to incidents when there is one."""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from ..db.models import Event, Explanation, Incident, User
from ..ui import cards
from ..ui.fa import esc, fa_num, utcnow
from . import audience
from .unit import Unit


async def request(u: Unit, target: User, question: str, incident: Incident | None = None,
                  class_id: int | None = None, student_id: int | None = None, parent: Event | None = None,
                  auto: bool = False) -> Explanation:
    ex = Explanation(incident_id=incident.id if incident else None,
                     class_id=class_id or (incident.class_id if incident else None),
                     student_id=student_id or (incident.student_id if incident else None),
                     requester_id=None if auto else u.actor_id, target_id=target.id, question=question,
                     chain_id=incident.chain_id if incident else None)
    u.s.add(ex)
    await u.s.flush()
    ev = await u.emit("explanation.requested", f"درخواست توضیح از {target.full_name}" + (f" (پرونده #{incident.id})" if incident else ""),
                      class_id=ex.class_id, student_id=ex.student_id, incident_id=ex.incident_id,
                      subject_user_id=target.id, parent=parent, chain_id=ex.chain_id,
                      payload={"explanation": ex.id, "auto": auto})
    ex.chain_id = ev.chain_id
    who = "سیستم صحت‌سنجی" if auto else cards.name(u.actor, with_role=True)
    text = f"📝 <b>درخواست توضیح</b> #{fa_num(ex.id)}\nاز طرف: {who}\n\n{question if auto else esc(question)}"
    await u.to_user(ev, target, text, [[("✍️ نوشتن پاسخ", f"ex:{ex.id}")]], "explain_target", allow_actor=True)
    return ex


async def answer(u: Unit, ex: Explanation, text: str, clean: str | None = None) -> Event:
    ex.answer = text
    ex.status = "answered"
    ex.answered_at = utcnow()
    ev = await u.emit("explanation.answered", f"پاسخ درخواست توضیح #{ex.id} از {u.actor.full_name if u.actor else ''}",
                      class_id=ex.class_id, student_id=ex.student_id, incident_id=ex.incident_id,
                      chain_id=ex.chain_id, subject_user_id=ex.target_id,
                      payload={"explanation": ex.id, "clean": clean})
    body = esc(clean or text)
    msg = (f"💬 <b>پاسخ درخواست توضیح</b> #{fa_num(ex.id)}\nاز: {cards.name(u.actor, with_role=True)}\n\n"
           f"❓ {esc(ex.question) if ex.requester_id else ex.question}\n\n🗨 {body}")
    buttons = [[("📂 پرونده", f"in:{ex.incident_id}")]] if ex.incident_id else None
    if ex.requester_id:
        await u.to_user(ev, await u.s.get(User, ex.requester_id), msg, buttons, "requester")
    if ex.incident_id:
        inc = await u.s.get(Incident, ex.incident_id)
        await u.to_chats(ev, await audience.chats(u.s, "management"), msg, buttons)
        if inc and inc.class_id:
            from ..db.models import Klass
            k = await u.s.get(Klass, inc.class_id)
            await u.to_users(ev, await audience.class_heads(u.s, k), msg, buttons, "head")
    return ev


async def remind_and_expire(u: Unit) -> int:
    hours = u.settings.explanation_timeout_hours
    now = utcnow()
    rows = await u.s.execute(select(Explanation).where(Explanation.status == "open"))
    n = 0
    for ex in rows.scalars().all():
        age = now - ex.created_at
        target = await u.s.get(User, ex.target_id)
        if age > timedelta(hours=hours):
            ex.status = "expired"
            ev = await u.emit("explanation.expired", f"درخواست توضیح #{ex.id} از {target.full_name} بی‌پاسخ ماند",
                              class_id=ex.class_id, incident_id=ex.incident_id, chain_id=ex.chain_id,
                              subject_user_id=ex.target_id)
            if ex.requester_id:
                await u.to_user(ev, await u.s.get(User, ex.requester_id),
                                f"⌛️ درخواست توضیح #{fa_num(ex.id)} از {cards.name(target)} بی‌پاسخ ماند.", None, "requester")
            await u.to_chats(ev, await audience.chats(u.s, "management"),
                             f"⌛️ درخواست توضیح #{fa_num(ex.id)} از {cards.name(target)} بی‌پاسخ ماند.")
            n += 1
        elif age > timedelta(hours=hours / 2) and not ex.reminded:
            ex.reminded = True
            await u.to_user(None, target, f"⏰ <b>یادآوری</b>: درخواست توضیح #{fa_num(ex.id)} هنوز پاسخ نگرفته.\n\n{ex.question}",
                            [[("✍️ نوشتن پاسخ", f"ex:{ex.id}")]], "reminder", allow_actor=True)
    return n

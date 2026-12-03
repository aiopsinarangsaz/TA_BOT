"""Staff-to-staff messages. The original text is always kept next to the rewritten one."""
from __future__ import annotations

from ..db.models import Klass, StaffMessage, Student, User
from ..ui import cards
from ..ui.fa import esc, fa_num
from . import personas
from .catalog import MSG_CATEGORY_LABEL, URGENCY_LABEL
from .unit import Unit


async def send(u: Unit, recipient: User, raw: str, clean: str | None, data: dict | None, *,
               class_id: int | None = None, student_id: int | None = None, session_id: int | None = None,
               reply_to: StaffMessage | None = None, use_clean: bool = True) -> StaffMessage:
    data = data or {}
    msg = StaffMessage(sender_id=u.actor_id, recipient_id=recipient.id, class_id=class_id, student_id=student_id,
                       session_id=session_id, reply_to_id=reply_to.id if reply_to else None, raw_text=raw,
                       clean_text=clean, used_clean=bool(clean and use_clean), category=data.get("category"),
                       urgency=data.get("urgency"), data=data or None,
                       chain_id=reply_to.chain_id if reply_to else None)
    u.s.add(msg)
    await u.s.flush()
    k = await u.s.get(Klass, class_id) if class_id else None
    st = await u.s.get(Student, student_id) if student_id else None
    ev = await u.emit("message.sent", f"پیام {u.actor.full_name if u.actor else ''} به {recipient.full_name}"
                      + (f" درباره {st.full_name}" if st else "") + (f" ({k.code})" if k else ""),
                      class_id=class_id, student_id=student_id, session_id=session_id,
                      subject_user_id=recipient.id, chain_id=msg.chain_id,
                      payload={"message": msg.id, "category": msg.category, "urgency": msg.urgency,
                               "rewritten": msg.used_clean})
    msg.chain_id = ev.chain_id
    lines = [f"✉️ <b>پیام از {cards.name(u.actor, with_role=True)}</b>"]
    ctx = []
    if k:
        ctx.append(cards.class_line(k))
    if st:
        ctx.append(f"🎓 {cards.name(st)}")
    if ctx:
        lines.append(" · ".join(ctx))
    tags = []
    if msg.category:
        tags.append(f"#{MSG_CATEGORY_LABEL.get(msg.category, msg.category).replace(' ', '_')}")
    if msg.urgency == "high":
        tags.append("🔴 " + URGENCY_LABEL["high"])
    if tags:
        lines.append(" ".join(tags))
    lines.append("")
    lines.append(esc(clean if msg.used_clean else raw))
    if msg.used_clean:
        lines.append("\n<i>متن پیام برای خوانایی مرتب شده؛ متن اصلی در دکمه زیر است.</i>")
    buttons = [[("↩️ پاسخ", f"mr:{msg.id}")]]
    extra = []
    if msg.used_clean:
        extra.append(("📄 متن اصلی", f"mo:{msg.id}"))
    if st:
        extra.append(("🎓 پرونده دانشجو", f"st:{st.id}"))
    if extra:
        buttons.append(extra)
    await u.to_user(ev, recipient, "\n".join(lines), buttons, "recipient")
    for note in (data.get("persona_notes") or [])[:5]:
        if st and isinstance(note, str) and note.strip():
            await personas.add_note(u, "student", st.id, note.strip(), source=f"message#{msg.id}", emit=False)
    return msg


def preview_text(raw: str, clean: str | None, data: dict | None, recipient: User) -> str:
    data = data or {}
    lines = [f"👀 <b>پیش‌نمایش پیام به {cards.name(recipient, with_role=True)}</b>"]
    if clean:
        lines += ["", "✨ <b>متن مرتب‌شده:</b>", esc(clean)]
    else:
        lines += ["", esc(raw)]
    meta = []
    if data.get("category"):
        meta.append(f"دسته: {MSG_CATEGORY_LABEL.get(data['category'], data['category'])}")
    if data.get("urgency"):
        meta.append(f"فوریت: {URGENCY_LABEL.get(data['urgency'], data['urgency'])}")
    if meta:
        lines += ["", "🏷 " + " · ".join(meta)]
    acts = data.get("actions") or []
    if acts:
        lines.append("🧩 کارهای پیشنهادی بعد از ارسال: " + "، ".join(fa_num(a.get("label", "")) for a in acts[:3]))
    return "\n".join(lines)

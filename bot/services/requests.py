"""Changes that need another person's approval (a mentor asks the teacher to move a session)."""
from __future__ import annotations

from datetime import datetime

from ..db.models import ChangeRequest, Klass, Session, User
from ..ui import cards
from ..ui.fa import esc, fa_num, jdt, utcnow
from . import audience, sessions
from .unit import Unit


async def create(u: Unit, kind: str, sess: Session, new_start: datetime, reason: str) -> ChangeRequest:
    k = await u.s.get(Klass, sess.class_id)
    approver = await u.s.get(User, sess.teacher_id) if sess.teacher_id else await audience.class_teacher(u.s, k.id)
    req = ChangeRequest(kind=kind, class_id=k.id, session_id=sess.id, requester_id=u.actor_id,
                        approver_id=approver.id if approver else None,
                        data={"new_start": new_start.isoformat(), "reason": reason})
    u.s.add(req)
    await u.s.flush()
    what = "جابجایی جلسه" if kind == "reschedule" else "جلسه جبرانی"
    ev = await u.emit("request.created", f"درخواست {what} برای کلاس {k.code} به {jdt(new_start)}",
                      class_id=k.id, session_id=sess.id, subject_user_id=req.approver_id,
                      payload={"request": req.id, "kind": kind, "new_start": new_start.isoformat(), "reason": reason})
    req.chain_id = ev.chain_id
    text = (f"📮 <b>درخواست {what}</b> #{fa_num(req.id)}\n{cards.class_title(k)}\n"
            f"🗓 جلسه: {cards.session_label(sess)}\n⏭ زمان پیشنهادی: <b>{jdt(new_start)}</b>\n"
            f"👤 درخواست‌کننده: {cards.name(u.actor, with_role=True)}")
    if reason:
        text += f"\n📝 {esc(reason)}"
    conflicts = await sessions.classes.teacher_conflicts(u.s, req.approver_id, new_start, sess.duration_min, sess.id)
    if conflicts:
        text += f"\n⚠️ این زمان با {fa_num(len(conflicts))} جلسه دیگر مدرس تداخل دارد."
    buttons = [[("👍 تأیید", f"rq:{req.id}:y"), ("👎 رد", f"rq:{req.id}:n")]]
    if approver:
        await u.to_user(ev, approver, text, buttons, "approver")
    else:
        await u.to_chats(ev, await audience.chats(u.s, "management"), text, buttons)
        await u.to_users(ev, await audience.managers(u.s), text, buttons, "manager")
    return req


async def decide(u: Unit, req: ChangeRequest, approve: bool, note: str = "") -> str:
    if req.status != "pending":
        return "already"
    req.status = "approved" if approve else "rejected"
    req.decided_at = utcnow()
    req.decision_note = note or None
    sess = await u.s.get(Session, req.session_id) if req.session_id else None
    k = await u.s.get(Klass, req.class_id)
    new_start = datetime.fromisoformat(req.data["new_start"])
    ev = await u.emit("request.approved" if approve else "request.rejected",
                      f"درخواست #{req.id} {'تأیید' if approve else 'رد'} شد", class_id=k.id,
                      session_id=req.session_id, chain_id=req.chain_id, subject_user_id=req.requester_id,
                      payload={"request": req.id, "note": note})
    if approve and sess is not None:
        if req.kind == "reschedule":
            await sessions.reschedule(u, sess, new_start, req.data.get("reason", ""), parent=ev)
        else:
            await sessions.schedule_makeup(u, sess, new_start, parent=ev)
    requester = await u.s.get(User, req.requester_id)
    await u.to_user(ev, requester,
                    f"{'👍' if approve else '👎'} درخواست #{fa_num(req.id)} برای {cards.class_line(k)} "
                    f"({jdt(new_start)}) {'تأیید' if approve else 'رد'} شد." + (f"\n📝 {esc(note)}" if note else ""),
                    None, "requester")
    return req.status

"""Personas: measured behaviour (from the database), rule-based tags, staff notes and an optional model-written summary.

Numbers are always computed from records; the language model only writes the narrative on top of them.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import (Attendance, ClassStaff, Enrollment, Event, Explanation, Incident, Klass, Persona, Session,
                         StaffMessage, Student, User, Verification)
from ..ui.fa import utcnow
from .unit import Unit

ENTITY_LABEL = {"student": "دانشجو", "teacher": "مدرس", "mentor": "منتور", "class": "کلاس"}


def _rate(a: int, b: int) -> float | None:
    return round(a / b, 3) if b else None


def _origin(sess: Session) -> str | None:
    return sess.cancel_origin_verified or sess.cancel_origin


async def student_metrics(s: AsyncSession, student_id: int, since: datetime | None = None) -> dict:
    now = utcnow()
    ens = (await s.execute(select(Enrollment).where(Enrollment.student_id == student_id))).scalars().all()
    held = 0
    cancelled_by_student = 0
    classes = []
    for e in ens:
        classes.append(e.class_id)
        q = select(Session).where(Session.class_id == e.class_id, Session.start_at >= (since or e.joined_at - timedelta(days=60)),
                                  Session.start_at <= now)
        for sess in (await s.execute(q)).scalars().all():
            if sess.status == "held":
                held += 1
            elif sess.status == "cancelled" and _origin(sess) == "student":
                cancelled_by_student += 1
    q = select(Attendance).where(Attendance.student_id == student_id)
    if since:
        q = q.join(Session, Session.id == Attendance.session_id).where(Session.start_at >= since)
    atts = (await s.execute(q)).scalars().all()
    absent = sum(1 for a in atts if a.status == "absent")
    excused = sum(1 for a in atts if a.status == "excused")
    late = [a for a in atts if a.status == "late"]
    unnotified = sum(1 for a in atts if a.status == "absent" and a.notified is False)
    return {
        "classes": len(set(classes)),
        "active_classes": sum(1 for e in ens if e.status == "active"),
        "held_sessions": held,
        "absent": absent, "excused": excused, "late": len(late),
        "avg_late_min": round(sum(a.late_min or 0 for a in late) / len(late), 1) if late else 0,
        "unnotified_absences": unnotified,
        "attendance_rate": _rate(held - absent - excused, held),
        "cancelled_by_student": cancelled_by_student,
    }


async def teacher_metrics(s: AsyncSession, user_id: int, since: datetime | None = None) -> dict:
    now = utcnow()
    q = select(Session).where(Session.teacher_id == user_id, Session.start_at <= now)
    if since:
        q = q.where(Session.start_at >= since)
    ss = (await s.execute(q)).scalars().all()
    held = [x for x in ss if x.status == "held"]
    cancelled = [x for x in ss if x.status == "cancelled"]
    by_teacher = [x for x in cancelled if _origin(x) == "teacher"]
    late = [x for x in held if (x.teacher_late_min or 0) > 0]
    announced = [x for x in late if x.announced_delay_min]
    not_reported = [x for x in ss if x.not_reported]
    open_unreported = [x for x in ss if x.status in ("scheduled", "started")]
    vs = (await s.execute(select(Verification).where(Verification.verifier_id == user_id,
                                                     Verification.verifier_role == "teacher"))).scalars().all()
    active = (await s.execute(select(func.count(func.distinct(ClassStaff.class_id))).join(Klass, Klass.id == ClassStaff.class_id)
                              .where(ClassStaff.user_id == user_id, ClassStaff.role == "teacher",
                                     ClassStaff.end_at.is_(None), Klass.status.in_(("planned", "active"))))).scalar_one()
    return {
        "active_classes": active,
        "sessions_due": len(ss), "held": len(held), "cancelled": len(cancelled),
        "cancelled_by_teacher": len(by_teacher),
        "late_sessions": len(late), "announced_late": len(announced),
        "avg_late_min": round(sum(x.teacher_late_min or 0 for x in late) / len(late), 1) if late else 0,
        "not_reported": len(not_reported), "unreported_open": len(open_unreported),
        "report_rate": _rate(len(ss) - len(not_reported) - len(open_unreported), len(ss)),
        **_verif_stats(vs),
    }


def _verif_stats(vs: list[Verification]) -> dict:
    asked = [v for v in vs if not v.is_reporter]
    answered = [v for v in asked if v.status == "answered"]
    expired = [v for v in asked if v.status == "expired"]
    mins = [(v.answered_at - v.asked_at).total_seconds() / 60 for v in answered if v.answered_at]
    return {
        "verif_asked": len(asked), "verif_answered": len(answered), "verif_expired": len(expired),
        "verif_avg_min": round(sum(mins) / len(mins)) if mins else None,
    }


async def mentor_metrics(s: AsyncSession, user_id: int, since: datetime | None = None) -> dict:
    ens = (await s.execute(select(Enrollment).where(Enrollment.mentor_id == user_id))).scalars().all()
    student_ids = {e.student_id for e in ens}
    vs = (await s.execute(select(Verification).where(Verification.verifier_id == user_id,
                                                     Verification.verifier_role == "mentor"))).scalars().all()
    stats = _verif_stats(list(vs))
    match = 0
    judged = 0
    for v in vs:
        if v.status != "answered" or v.is_reporter or v.answer == "unknown":
            continue
        inc = await s.get(Incident, v.incident_id)
        if inc and inc.verified_origin:
            judged += 1
            match += int(inc.verified_origin == v.answer)
    acks = []
    if student_ids:
        q = select(Attendance).where(Attendance.student_id.in_(student_ids), Attendance.status.in_(("absent", "excused")))
        acks = (await s.execute(q)).scalars().all()
    unnotified = [a for a in acks if a.notified is False]
    q = select(func.count(StaffMessage.id)).where(StaffMessage.sender_id == user_id)
    if since:
        q = q.where(StaffMessage.created_at >= since)
    msgs = (await s.execute(q)).scalar_one()
    exs = (await s.execute(select(Explanation).where(Explanation.target_id == user_id))).scalars().all()
    return {
        "students": len({e.student_id for e in ens if e.status == "active"}),
        "students_total": len(student_ids),
        **stats,
        "verif_match_rate": _rate(match, judged),
        "unnotified_absences": len(unnotified),
        "acks_knew": sum(1 for a in acks if a.mentor_ack == "knew"),
        "acks_unaware": sum(1 for a in acks if a.mentor_ack in ("followed", "unknown")),
        "messages_sent": msgs,
        "explanations_asked": len(exs),
        "explanations_answered": sum(1 for e in exs if e.status == "answered"),
    }


async def class_metrics(s: AsyncSession, class_id: int) -> dict:
    from . import classes as cls_svc
    k = await s.get(Klass, class_id)
    prog = await cls_svc.progress(s, k)
    ss = await cls_svc.sessions_of(s, class_id)
    by_origin: dict[str, int] = {}
    for x in ss:
        if x.status == "cancelled":
            o = _origin(x) or "unknown"
            by_origin[o] = by_origin.get(o, 0) + 1
    held_ids = [x.id for x in ss if x.status == "held"]
    atts = []
    if held_ids:
        atts = (await s.execute(select(Attendance).where(Attendance.session_id.in_(held_ids)))).scalars().all()
    students = (await s.execute(select(func.count(Enrollment.id)).where(Enrollment.class_id == class_id,
                                                                        Enrollment.status.in_(("active", "finished"))))).scalar_one()
    possible = students * len(held_ids)
    absent = sum(1 for a in atts if a.status in ("absent", "excused"))
    changes = (await s.execute(select(func.count(Event.id)).where(
        Event.class_id == class_id, Event.type.in_(("staff.teacher_changed", "staff.mentor_changed"))))).scalar_one()
    incidents = (await s.execute(select(func.count(Incident.id)).where(Incident.class_id == class_id))).scalar_one()
    return {
        "total": prog["total"], "held": prog["held"], "cancelled": prog["cancelled"],
        "cancelled_by": by_origin, "students": students,
        "attendance_rate": _rate(possible - absent, possible) if possible else None,
        "teacher_late": sum(1 for x in ss if (x.teacher_late_min or 0) > 0),
        "staff_changes": changes, "incidents": incidents,
        "unreported": prog["unreported"], "pending_makeups": prog["pending_makeups"],
    }


def tags_for(kind: str, m: dict) -> list[str]:
    t: list[str] = []
    if kind == "student":
        r = m.get("attendance_rate")
        if r is not None and m.get("held_sessions", 0) >= 3:
            t.append("حضور منظم" if r >= 0.9 else "غیبت زیاد" if r < 0.7 else "حضور متوسط")
        if m.get("unnotified_absences", 0) >= 2:
            t.append("غیبت بدون اطلاع مکرر")
        if m.get("late", 0) >= 3:
            t.append("تأخیر مکرر")
        if m.get("cancelled_by_student", 0) >= 2:
            t.append("لغو جلسه از طرف دانشجو")
    elif kind == "teacher":
        if m.get("late_sessions", 0) >= 3:
            t.append("تأخیر مکرر")
        elif m.get("held", 0) >= 5 and m.get("late_sessions", 0) == 0:
            t.append("وقت‌شناس")
        if m.get("cancelled_by_teacher", 0) >= 2:
            t.append("لغو از طرف مدرس")
        rr = m.get("report_rate")
        if rr is not None and m.get("sessions_due", 0) >= 4:
            t.append("گزارش‌دهی کامل" if rr >= 0.95 else "گزارش‌دهی ناقص" if rr < 0.8 else "گزارش‌دهی متوسط")
        if m.get("verif_expired", 0) >= 2:
            t.append("بی‌پاسخ در صحت‌سنجی")
    elif kind == "mentor":
        avg = m.get("verif_avg_min")
        if avg is not None:
            t.append("پاسخ‌گوی سریع" if avg <= 60 else "پاسخ‌گویی کند" if avg > 360 else "پاسخ‌گویی متوسط")
        mr = m.get("verif_match_rate")
        if mr is not None and m.get("verif_answered", 0) >= 3:
            t.append("اطلاعات دقیق" if mr >= 0.9 else "اطلاعات ناهم‌خوان" if mr < 0.7 else "")
        if m.get("acks_unaware", 0) >= 3:
            t.append("بی‌خبر از غیبت‌ها")
    elif kind == "class":
        r = m.get("attendance_rate")
        if r is not None:
            t.append("حضور خوب" if r >= 0.85 else "حضور ضعیف" if r < 0.7 else "حضور متوسط")
        if sum((m.get("cancelled_by") or {}).values()) >= 3:
            t.append("لغو زیاد")
        if m.get("staff_changes", 0):
            t.append("تغییر کادر در طول دوره")
    return [x for x in t if x]


async def compute(s: AsyncSession, kind: str, entity_id: int) -> dict:
    if kind == "student":
        return await student_metrics(s, entity_id)
    if kind == "teacher":
        return await teacher_metrics(s, entity_id)
    if kind == "mentor":
        return await mentor_metrics(s, entity_id)
    return await class_metrics(s, entity_id)


async def get(s: AsyncSession, kind: str, entity_id: int, refresh: bool = True) -> Persona:
    p = (await s.execute(select(Persona).where(Persona.entity_type == kind, Persona.entity_id == entity_id))).scalar_one_or_none()
    if p is None:
        p = Persona(entity_type=kind, entity_id=entity_id, metrics={}, tags=[], notes=[])
        s.add(p)
        refresh = True
    if refresh:
        p.metrics = await compute(s, kind, entity_id)
        p.tags = tags_for(kind, p.metrics)
        p.updated_at = utcnow()
    await s.flush()
    return p


async def add_note(u: Unit, kind: str, entity_id: int, text: str, source: str = "manual", emit: bool = True) -> Persona:
    p = await get(u.s, kind, entity_id, refresh=False)
    notes = list(p.notes or [])
    notes.append({"at": utcnow().isoformat(timespec="minutes"), "by": u.actor_id, "source": source, "text": text[:600]})
    p.notes = notes[-60:]
    if emit:
        kw = {"student_id": entity_id} if kind == "student" else {"class_id": entity_id} if kind == "class" else {
            "subject_user_id": entity_id}
        await u.emit("persona.note", f"یادداشت برای {kind}#{entity_id}", payload={"kind": kind, "text": text[:300]}, **kw)
    return p


async def entity_name(s: AsyncSession, kind: str, entity_id: int) -> str:
    if kind == "student":
        st = await s.get(Student, entity_id)
        return st.full_name if st else "?"
    if kind == "class":
        k = await s.get(Klass, entity_id)
        return f"{k.title} ({k.code})" if k else "?"
    user = await s.get(User, entity_id)
    return user.full_name if user else "?"

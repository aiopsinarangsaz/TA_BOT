"""Read-only reporting over the central database (all numbers come from SQL, never from a model)."""
from __future__ import annotations

import io
from collections import Counter, defaultdict
from datetime import datetime, timedelta

import jdatetime
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import (Attendance, Event, Explanation, Incident, Klass, Notification, Session, Student,
                         User, Verification)
from ..ui.fa import local_combine, local_now, to_local, utcnow
from .catalog import ATT_LABEL, EVENTS, INCIDENT_LABEL, INCIDENT_STATUS_LABEL, ORIGIN_LABEL, SESSION_STATUS_LABEL

PERIODS = {"today": "امروز", "yesterday": "دیروز", "7d": "۷ روز اخیر", "30d": "۳۰ روز اخیر",
           "month": "ماه جاری (شمسی)", "all": "از ابتدا"}


def period(key: str) -> tuple[datetime | None, datetime | None, str]:
    now = local_now()
    today = now.date()
    from datetime import time
    start_today = local_combine(today, time(0, 0))
    if key == "today":
        return start_today, start_today + timedelta(days=1), PERIODS[key]
    if key == "yesterday":
        return start_today - timedelta(days=1), start_today, PERIODS[key]
    if key == "7d":
        return start_today - timedelta(days=6), start_today + timedelta(days=1), PERIODS[key]
    if key == "30d":
        return start_today - timedelta(days=29), start_today + timedelta(days=1), PERIODS[key]
    if key == "month":
        j = jdatetime.date.fromgregorian(date=today)
        first = jdatetime.date(j.year, j.month, 1).togregorian()
        return local_combine(first, time(0, 0)), start_today + timedelta(days=1), PERIODS[key]
    return None, None, PERIODS["all"]


def _in(q, col, start, end):
    if start is not None:
        q = q.where(col >= start)
    if end is not None:
        q = q.where(col < end)
    return q


def _scope(q, col, class_ids: set[int] | None):
    if class_ids is not None:
        q = q.where(col.in_(class_ids or {-1}))
    return q


def origin_of(sess: Session) -> str:
    return sess.cancel_origin_verified or sess.cancel_origin or "unknown"


async def overview(s: AsyncSession, class_ids: set[int] | None, start, end) -> dict:
    now = utcnow()
    q = _scope(_in(select(Session), Session.start_at, start, end), Session.class_id, class_ids)
    ss = (await s.execute(q)).scalars().all()
    past = [x for x in ss if x.start_at <= now]
    cancelled = [x for x in ss if x.status == "cancelled"]
    by_origin = Counter(origin_of(x) for x in cancelled)
    verified = sum(1 for x in cancelled if x.cancel_origin_verified)
    sess_ids = [x.id for x in ss]
    atts = []
    if sess_ids:
        atts = (await s.execute(select(Attendance).where(Attendance.session_id.in_(sess_ids)))).scalars().all()
    att = Counter(a.status for a in atts)
    unnotified = sum(1 for a in atts if a.status == "absent" and a.notified is False)
    iq = _scope(_in(select(Incident), Incident.created_at, start, end), Incident.class_id, class_ids)
    incs = (await s.execute(iq)).scalars().all()
    open_q = _scope(select(Incident).where(Incident.status.in_(("open", "verifying", "disputed", "unverified"))),
                    Incident.class_id, class_ids)
    open_incs = (await s.execute(open_q)).scalars().all()
    nq = _in(select(Notification.status, func.count(Notification.id)), Notification.created_at, start, end)
    notif = dict((await s.execute(nq.group_by(Notification.status))).all())
    return {
        "sessions": len(ss), "past": len(past),
        "held": sum(1 for x in ss if x.status == "held"),
        "upcoming": sum(1 for x in ss if x.status == "scheduled" and x.start_at > now),
        "cancelled": len(cancelled), "cancel_by_origin": dict(by_origin), "cancel_verified": verified,
        "makeups": sum(1 for x in ss if x.kind == "makeup"),
        "rescheduled": sum(1 for x in ss if x.original_start_at is not None),
        "unreported": sum(1 for x in past if x.status in ("scheduled", "started")
                          and x.start_at + timedelta(minutes=x.duration_min) < now),
        "not_reported_flag": sum(1 for x in ss if x.not_reported),
        "teacher_late": sum(1 for x in ss if (x.teacher_late_min or 0) > 0),
        "att": dict(att), "unnotified": unnotified,
        "incidents": len(incs), "incidents_by_kind": dict(Counter(i.kind for i in incs)),
        "open_incidents": len(open_incs),
        "disputed": sum(1 for i in open_incs if i.status == "disputed"),
        "unverified": sum(1 for i in open_incs if i.status == "unverified"),
        "verifying": sum(1 for i in open_incs if i.status == "verifying"),
        "notif": notif,
    }


async def cancellations(s: AsyncSession, class_ids, start, end) -> list[tuple[Session, Klass, User | None, Incident | None]]:
    q = _scope(_in(select(Session).where(Session.status == "cancelled"), Session.start_at, start, end),
               Session.class_id, class_ids).order_by(Session.start_at.desc())
    out = []
    for sess in (await s.execute(q)).scalars().all():
        k = await s.get(Klass, sess.class_id)
        t = await s.get(User, sess.teacher_id) if sess.teacher_id else None
        inc = (await s.execute(select(Incident).where(Incident.session_id == sess.id,
                                                      Incident.kind == "cancellation"))).scalars().first()
        out.append((sess, k, t, inc))
    return out


def group_cancellations(rows, by: str) -> list[tuple[str, int, Counter]]:
    groups: dict[str, Counter] = defaultdict(Counter)
    for sess, k, t, _ in rows:
        key = {"origin": ORIGIN_LABEL.get(origin_of(sess), "نامشخص"), "class": f"{k.title} ({k.code})",
               "teacher": t.full_name if t else "—"}[by]
        groups[key][origin_of(sess)] += 1
    return sorted(((k, sum(c.values()), c) for k, c in groups.items()), key=lambda x: -x[1])


async def absences(s: AsyncSession, class_ids, start, end, only_unnotified: bool = False):
    q = (select(Attendance, Session, Student).join(Session, Session.id == Attendance.session_id)
         .join(Student, Student.id == Attendance.student_id)
         .where(Attendance.status.in_(("absent", "late", "excused"))))
    q = _scope(_in(q, Session.start_at, start, end), Session.class_id, class_ids)
    if only_unnotified:
        q = q.where(Attendance.status == "absent", Attendance.notified.is_(False))
    rows = (await s.execute(q.order_by(Session.start_at.desc()))).all()
    out = []
    for a, sess, st in rows:
        k = await s.get(Klass, sess.class_id)
        out.append((a, sess, st, k))
    return out


async def teacher_table(s: AsyncSession, class_ids, start, end) -> list[dict]:
    now = utcnow()
    q = _scope(_in(select(Session).where(Session.start_at <= now), Session.start_at, start, end), Session.class_id, class_ids)
    by_t: dict[int, list[Session]] = defaultdict(list)
    for x in (await s.execute(q)).scalars().all():
        if x.teacher_id:
            by_t[x.teacher_id].append(x)
    out = []
    for tid, ss in by_t.items():
        t = await s.get(User, tid)
        late = [x for x in ss if (x.teacher_late_min or 0) > 0]
        out.append({
            "user": t, "due": len(ss), "held": sum(1 for x in ss if x.status == "held"),
            "cancelled": sum(1 for x in ss if x.status == "cancelled"),
            "by_teacher": sum(1 for x in ss if x.status == "cancelled" and origin_of(x) == "teacher"),
            "late": len(late), "avg_late": round(sum(x.teacher_late_min or 0 for x in late) / len(late)) if late else 0,
            "unannounced_late": sum(1 for x in late if not x.announced_delay_min),
            "not_reported": sum(1 for x in ss if x.not_reported or (x.status in ("scheduled", "started") and
                                                                    x.start_at + timedelta(minutes=x.duration_min) < now)),
        })
    return sorted(out, key=lambda r: (-r["by_teacher"], -r["late"], -r["not_reported"]))


async def mentor_table(s: AsyncSession, user_ids: set[int] | None) -> list[dict]:
    from . import personas
    from .catalog import MENTOR, HEAD
    users = (await s.execute(select(User).where(User.active.is_(True)))).scalars().all()
    out = []
    for m in users:
        if not m.has(MENTOR, HEAD):
            continue
        if user_ids is not None and m.id not in user_ids:
            continue
        out.append({"user": m, **(await personas.mentor_metrics(s, m.id))})
    return sorted(out, key=lambda r: -(r.get("verif_expired") or 0))


async def incidents(s: AsyncSession, class_ids, status: str | None = "open", limit: int = 40) -> list[Incident]:
    q = select(Incident)
    if status == "open":
        q = q.where(Incident.status.in_(("open", "verifying", "disputed", "unverified")))
    elif status:
        q = q.where(Incident.status == status)
    q = _scope(q, Incident.class_id, class_ids)
    return list((await s.execute(q.order_by(Incident.created_at.desc()).limit(limit))).scalars().all())


async def chain(s: AsyncSession, chain_id: int) -> list[tuple[Event, dict]]:
    evs = (await s.execute(select(Event).where(Event.chain_id == chain_id).order_by(Event.id))).scalars().all()
    out = []
    for ev in evs:
        rows = (await s.execute(select(Notification.status, func.count(Notification.id))
                                .where(Notification.event_id == ev.id).group_by(Notification.status))).all()
        out.append((ev, dict(rows)))
    return out


async def events_for(s: AsyncSession, *, class_id: int | None = None, student_id: int | None = None,
                     user_id: int | None = None, class_ids=None, types: tuple[str, ...] | None = None,
                     limit: int = 30) -> list[Event]:
    q = select(Event)
    if class_id is not None:
        q = q.where(Event.class_id == class_id)
    if student_id is not None:
        q = q.where(Event.student_id == student_id)
    if user_id is not None:
        q = q.where((Event.subject_user_id == user_id) | (Event.actor_id == user_id))
    if class_ids is not None:
        q = q.where(Event.class_id.in_(class_ids or {-1}))
    if types:
        q = q.where(Event.type.in_(types))
    return list((await s.execute(q.order_by(Event.id.desc()).limit(limit))).scalars().all())


# ------------------------------------------------------------------ Excel export
def _fmt(dt: datetime | None) -> str:
    if dt is None:
        return ""
    loc = to_local(dt)
    j = jdatetime.datetime.fromgregorian(datetime=loc.replace(tzinfo=None))
    return j.strftime("%Y/%m/%d %H:%M")


async def export_xlsx(s: AsyncSession, class_ids, start, end) -> bytes:
    import openpyxl
    from openpyxl.styles import Font

    wb = openpyxl.Workbook()
    names: dict[int, str] = {u.id: u.full_name for u in (await s.execute(select(User))).scalars().all()}
    students: dict[int, str] = {x.id: x.full_name for x in (await s.execute(select(Student))).scalars().all()}
    klasses: dict[int, Klass] = {k.id: k for k in (await s.execute(select(Klass))).scalars().all()}

    def sheet(title: str, header: list[str], first: bool = False):
        ws = wb.active if first else wb.create_sheet()
        ws.title = title
        ws.sheet_view.rightToLeft = True
        ws.append(header)
        for c in ws[1]:
            c.font = Font(bold=True)
        return ws

    ws = sheet("کلاس‌ها", ["کد", "عنوان", "دسته", "وضعیت", "روزها", "ساعت", "شروع", "جلسات برنامه"], first=True)
    for k in klasses.values():
        if class_ids is not None and k.id not in class_ids:
            continue
        ws.append([k.code, k.title, k.category, k.status, ",".join(map(str, k.weekdays or [])), k.start_time or "",
                   str(k.start_date or ""), k.planned_sessions or ""])

    ws = sheet("جلسات", ["کلاس", "شماره", "نوع", "وضعیت", "زمان", "زمان اولیه", "مدرس", "تأخیر مدرس",
                         "منشأ لغو (اعلامی)", "منشأ لغو (تأییدشده)", "دلیل", "گزارش‌نشده"])
    q = _scope(_in(select(Session), Session.start_at, start, end), Session.class_id, class_ids).order_by(Session.start_at)
    for x in (await s.execute(q)).scalars().all():
        k = klasses.get(x.class_id)
        ws.append([k.code if k else "", x.seq or "", x.kind, SESSION_STATUS_LABEL.get(x.status, x.status), _fmt(x.start_at),
                   _fmt(x.original_start_at), names.get(x.teacher_id, ""), x.teacher_late_min or "",
                   ORIGIN_LABEL.get(x.cancel_origin or "", ""), ORIGIN_LABEL.get(x.cancel_origin_verified or "", ""),
                   x.cancel_reason or "", "بله" if x.not_reported else ""])

    ws = sheet("حضور و غیاب", ["کلاس", "جلسه", "تاریخ", "دانشجو", "وضعیت", "تأخیر", "اطلاع قبلی", "پیگیری منتور", "یادداشت"])
    for a, sess, st, k in await absences(s, class_ids, start, end):
        ws.append([k.code, sess.seq or "", _fmt(sess.start_at), st.full_name, ATT_LABEL.get(a.status, a.status),
                   a.late_min or "", {True: "بله", False: "خیر"}.get(a.notified, ""), a.mentor_ack or "", a.note or ""])

    ws = sheet("پرونده‌ها", ["شماره", "نوع", "وضعیت", "عنوان", "کلاس", "ثبت‌کننده", "منشأ اعلامی", "منشأ تأییدشده",
                             "نتیجه", "ایجاد", "بسته‌شدن", "زنجیره"])
    q = _scope(_in(select(Incident), Incident.created_at, start, end), Incident.class_id, class_ids)
    for i in (await s.execute(q.order_by(Incident.id))).scalars().all():
        k = klasses.get(i.class_id)
        ws.append([i.id, INCIDENT_LABEL.get(i.kind, i.kind), INCIDENT_STATUS_LABEL.get(i.status, i.status), i.title,
                   k.code if k else "", names.get(i.reported_by, ""), ORIGIN_LABEL.get(i.claimed_origin or "", ""),
                   ORIGIN_LABEL.get(i.verified_origin or "", ""), i.resolution or "", _fmt(i.created_at),
                   _fmt(i.closed_at), i.chain_id or ""])

    ws = sheet("صحت‌سنجی", ["پرونده", "نقش", "نام", "وضعیت", "پاسخ", "ثبت‌کننده", "پرسش", "پاسخ در", "یادداشت"])
    vq = select(Verification, Incident).join(Incident, Incident.id == Verification.incident_id)
    vq = _scope(_in(vq, Verification.asked_at, start, end), Incident.class_id, class_ids)
    for v, i in (await s.execute(vq)).all():
        ws.append([i.id, v.verifier_role, names.get(v.verifier_id, ""), v.status, ORIGIN_LABEL.get(v.answer or "", ""),
                   "بله" if v.is_reporter else "", _fmt(v.asked_at), _fmt(v.answered_at), v.note or ""])

    ws = sheet("درخواست توضیح", ["شماره", "پرونده", "از", "به", "پرسش", "پاسخ", "وضعیت", "ایجاد", "پاسخ"])
    eq = _in(select(Explanation), Explanation.created_at, start, end)
    for e in (await s.execute(eq)).scalars().all():
        if class_ids is not None and e.class_id not in class_ids:
            continue
        ws.append([e.id, e.incident_id or "", names.get(e.requester_id, "سیستم"), names.get(e.target_id, ""), e.question,
                   e.answer or "", e.status, _fmt(e.created_at), _fmt(e.answered_at)])

    ws = sheet("رویدادها", ["شناسه", "زمان", "نوع", "شرح", "عامل", "نقش", "منبع", "کلاس", "دانشجو", "پرونده", "زنجیره", "والد"])
    evq = _in(select(Event), Event.ts, start, end)
    if class_ids is not None:
        evq = evq.where(Event.class_id.in_(class_ids or {-1}))
    for ev in (await s.execute(evq.order_by(Event.id))).scalars().all():
        k = klasses.get(ev.class_id)
        ws.append([ev.id, _fmt(ev.ts), EVENTS.get(ev.type, ("", ev.type))[1], ev.summary, names.get(ev.actor_id, ""),
                   ev.actor_role or "", ev.source, k.code if k else "", students.get(ev.student_id, ""),
                   ev.incident_id or "", ev.chain_id or "", ev.parent_id or ""])

    ws = sheet("اعلان‌ها", ["رویداد", "مخاطب", "نوع", "وضعیت", "خطا", "زمان"])
    nq = _in(select(Notification), Notification.created_at, start, end)
    for n in (await s.execute(nq.order_by(Notification.id))).scalars().all():
        who = names.get(n.user_id, "") if n.target_kind == "user" else f"chat:{n.tg_chat_id}"
        ws.append([n.event_id or "", who, n.audience, n.status, (n.error or "")[:200], _fmt(n.created_at)])

    for w in wb.worksheets:
        for col in w.columns:
            width = max((len(str(c.value or "")) for c in col[:200]), default=8)
            w.column_dimensions[col[0].column_letter].width = min(max(10, width + 2), 60)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()

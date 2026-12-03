"""Text cards (Telegram HTML) used in menus and notifications."""
from __future__ import annotations

from datetime import timedelta

from ..db.models import Incident, Klass, Session, Student, User
from ..services.catalog import (CATEGORY_ICON, CATEGORY_LABEL, CLASS_STATUS_LABEL, DELIVERY_LABEL,
                                INCIDENT_LABEL, INCIDENT_STATUS_ICON, INCIDENT_STATUS_LABEL, ORIGIN_LABEL,
                                ROLE_ICON, SESSION_KIND_LABEL, SESSION_STATUS_ICON, SESSION_STATUS_LABEL,
                                primary_role, roles_label)
from .fa import WEEKDAYS, esc, fa_num, hm, jdate, jdt

LINE = "┄┄┄┄┄┄┄┄┄┄┄┄"


def name(u: User | Student | None, with_role: bool = False) -> str:
    if u is None:
        return "—"
    if with_role and isinstance(u, User):
        r = primary_role(u.roles)
        return f"{ROLE_ICON.get(r, '')} {esc(u.full_name)}".strip()
    return esc(u.full_name)


def weekdays_text(days: list[int] | None) -> str:
    return "، ".join(WEEKDAYS[d] for d in (days or []) if 0 <= d <= 6) or "—"


def class_title(k: Klass) -> str:
    return f"{CATEGORY_ICON.get(k.category, '')} <b>{esc(k.title)}</b> <code>{esc(k.code)}</code>"


def class_line(k: Klass) -> str:
    return f"{CATEGORY_ICON.get(k.category, '')} {esc(k.title)} ({esc(k.code)})"


def session_label(sess: Session, with_status: bool = False) -> str:
    num = f"جلسه {fa_num(sess.seq)}" if sess.seq else "جلسه"
    kind = f" ({SESSION_KIND_LABEL[sess.kind]})" if sess.kind != "regular" else ""
    s = f"{num}{kind} — {jdt(sess.start_at)}"
    if with_status:
        s = f"{SESSION_STATUS_ICON.get(sess.status, '')} {s}"
    return s


def session_short(sess: Session) -> str:
    num = fa_num(sess.seq) if sess.seq else "–"
    return f"{SESSION_STATUS_ICON.get(sess.status, '')} {num}. {jdate(sess.start_at)} {hm(sess.start_at)}"


def end_time(sess: Session):
    return sess.start_at + timedelta(minutes=sess.duration_min or 0)


def class_card(k: Klass, teacher: User | None, mentors: list[User], prog: dict | None = None,
               students_n: int | None = None) -> str:
    lines = [class_title(k), LINE]
    lines.append(f"📂 {CATEGORY_LABEL.get(k.category, k.category)} · {DELIVERY_LABEL.get(k.delivery, k.delivery)}"
                 + (f" · ترم {esc(fa_num(k.term))}" if k.term else ""))
    if k.course_type:
        lines.append(f"🏷 {esc(k.course_type)}")
    lines.append(f"👨‍🏫 مدرس: {name(teacher)}")
    if mentors:
        lines.append("🤝 منتور: " + "، ".join(name(m) for m in mentors[:6]))
    when = weekdays_text(k.weekdays)
    if k.start_time:
        when += f" · ساعت {fa_num(k.start_time)}"
    lines.append(f"🗓 {when} ({fa_num(k.duration_min)} دقیقه)")
    if k.start_date:
        lines.append(f"🚀 شروع: {jdate(k.start_date, with_year=True)}")
    if k.office:
        lines.append(f"📍 {esc(k.office)}")
    if k.age_group:
        lines.append(f"👶 رده سنی: {esc(k.age_group)}")
    if students_n is not None:
        cap = f" از {fa_num(k.capacity)}" if k.capacity else ""
        lines.append(f"🎓 دانشجو: {fa_num(students_n)}{cap}")
    lines.append(f"📌 وضعیت: {CLASS_STATUS_LABEL.get(k.status, k.status)}")
    if prog:
        lines.append(LINE)
        lines.append(f"📈 پیشرفت: {fa_num(prog['held'])} از {fa_num(prog['total'])} جلسه برگزار شده"
                     + (f" · {fa_num(prog['cancelled'])} لغو" if prog.get("cancelled") else ""))
        if prog.get("next"):
            nxt = prog["next"]
            tag = " 🏁 (آخرین جلسه)" if prog.get("next_is_last") else ""
            lines.append(f"⏭ جلسه بعد: {session_label(nxt)}{tag}")
        if prog.get("pending_makeups"):
            lines.append(f"🔁 جبرانی‌های تعیین‌نشده: {fa_num(prog['pending_makeups'])}")
    return "\n".join(lines)


def public_class_card(k: Klass, teacher: User | None, total_sessions: int | None) -> str:
    """Announcement-channel card (no internal data)."""
    head = " ".join(x for x in (DELIVERY_LABEL.get(k.delivery, ""), esc(k.course_type or ""), f"<b>{esc(k.title)}</b>") if x)
    lines = [f"📣 {head}"]
    if k.term:
        lines.append(f"ترم {esc(fa_num(k.term))}")
    when = weekdays_text(k.weekdays)
    if k.start_time:
        lines.append(f"🗓 روزهای برگزاری: {when} ساعت {fa_num(k.start_time)}")
    else:
        lines.append(f"🗓 روزهای برگزاری: {when}")
    if teacher:
        lines.append(f"👨‍🏫 مدرس: {name(teacher)}")
    if k.start_date:
        extra = f" ({fa_num(total_sessions)} جلسه {fa_num(k.duration_min)} دقیقه‌ای)" if total_sessions else ""
        lines.append(f"🚀 شروع از {jdate(k.start_date)}{extra}")
    if k.age_group:
        lines.append(f"👶 {esc(k.age_group)}")
    if k.capacity:
        lines.append(f"👥 ظرفیت: {fa_num(k.capacity)} نفر")
    if k.office:
        lines.append(f"📍 محل برگزاری: {esc(k.office)}")
    lines.append(f"🏷 {CATEGORY_LABEL.get(k.category, '')} · کد کلاس {esc(k.code)}")
    return "\n".join(lines)


def user_card(u: User, team_name: str | None = None) -> str:
    lines = [f"{name(u, with_role=True)}", LINE, f"🎭 نقش: {roles_label(u.roles)}"]
    if team_name:
        lines.append(f"🤝 تیم: {esc(team_name)}")
    if u.phone:
        lines.append(f"📱 {esc(fa_num(u.phone))}")
    lines.append("🔗 تلگرام: " + ("وصل است ✅" if u.tg_id else "هنوز وصل نشده ⚠️"))
    if not u.active:
        lines.append("⛔️ غیرفعال")
    return "\n".join(lines)


def incident_head(inc: Incident) -> str:
    st = f"{INCIDENT_STATUS_ICON.get(inc.status, '')} {INCIDENT_STATUS_LABEL.get(inc.status, inc.status)}"
    lines = [f"📂 <b>پرونده #{fa_num(inc.id)}</b> — {INCIDENT_LABEL.get(inc.kind, inc.kind)}",
             f"{esc(inc.title)}", f"وضعیت: {st}"]
    if inc.claimed_origin:
        lines.append(f"منشأ اعلام‌شده: {ORIGIN_LABEL.get(inc.claimed_origin, inc.claimed_origin)}")
    if inc.verified_origin:
        lines.append(f"منشأ تأییدشده: <b>{ORIGIN_LABEL.get(inc.verified_origin, inc.verified_origin)}</b>")
    lines.append(f"🕒 {jdt(inc.created_at)}")
    return "\n".join(lines)


def session_status(sess: Session) -> str:
    return f"{SESSION_STATUS_ICON.get(sess.status, '')} {SESSION_STATUS_LABEL.get(sess.status, sess.status)}"

"""Closed vocabularies: roles, labels and event types (Persian labels for the UI)."""
from __future__ import annotations

ADMIN, DEPUTY, HEAD, MENTOR, TEACHER = "admin", "deputy", "head_mentor", "mentor", "teacher"
ROLES = (ADMIN, DEPUTY, HEAD, MENTOR, TEACHER)
ROLE_LABEL = {
    ADMIN: "مدیر",
    DEPUTY: "معاون آموزشی",
    HEAD: "سرگروه منتورها",
    MENTOR: "منتور",
    TEACHER: "مدرس",
}
ROLE_ICON = {ADMIN: "👑", DEPUTY: "🧭", HEAD: "🧑‍✈️", MENTOR: "🤝", TEACHER: "👨‍🏫"}
MANAGERS = (ADMIN, DEPUTY)

CATEGORY_LABEL = {"private": "خصوصی", "semi": "نیمه‌خصوصی", "group": "گروهی"}
CATEGORY_ICON = {"private": "👤", "semi": "👥", "group": "🏫"}
DELIVERY_LABEL = {"in_person": "حضوری", "online": "آنلاین", "hybrid": "ترکیبی"}
CLASS_STATUS_LABEL = {"planned": "در انتظار شروع", "active": "در حال برگزاری", "finished": "پایان‌یافته",
                      "cancelled": "لغوشده"}
SESSION_STATUS_LABEL = {"scheduled": "برنامه‌ریزی‌شده", "started": "در حال برگزاری", "held": "برگزار شد",
                        "cancelled": "لغو شد"}
SESSION_STATUS_ICON = {"scheduled": "🕒", "started": "▶️", "held": "✅", "cancelled": "❌"}
SESSION_KIND_LABEL = {"regular": "عادی", "makeup": "جبرانی", "extra": "اضافه"}

ORIGIN_LABEL = {"student": "دانشجو", "teacher": "مدرس", "academy": "آکادمی", "unknown": "نامشخص",
                "held": "برگزار شده"}
ORIGIN_ICON = {"student": "🎓", "teacher": "👨‍🏫", "academy": "🏛", "unknown": "❔", "held": "✅"}

ATT_LABEL = {"present": "حاضر", "absent": "غایب", "late": "با تأخیر", "excused": "غیبت با اطلاع"}
ATT_ICON = {"present": "✅", "absent": "❌", "late": "⏰", "excused": "🟡"}

INCIDENT_LABEL = {
    "cancellation": "لغو جلسه",
    "not_reported": "عدم گزارش جلسه",
    "unnotified_absence": "غیبت بدون اطلاع",
    "teacher_late": "تأخیر مدرس",
    "outsider_report": "گزارش از فرد بدون حساب",
    "complaint": "شکایت/مشکل",
}
INCIDENT_STATUS_LABEL = {
    "open": "باز", "verifying": "در حال صحت‌سنجی", "confirmed": "تأییدشده", "disputed": "مغایرت",
    "unverified": "تأییدنشده (پاسخ ناکافی)", "resolved": "رسیدگی‌شده", "dismissed": "بسته‌شده",
}
INCIDENT_STATUS_ICON = {"open": "🟠", "verifying": "🔎", "confirmed": "✅", "disputed": "⚠️",
                        "unverified": "❔", "resolved": "✔️", "dismissed": "⚪️"}

CHAT_PURPOSE_LABEL = {
    "class": "گروه کلاس (دانشجوها)",
    "teachers": "گروه هماهنگی اساتید",
    "mentor_team": "گروه تیم منتورها",
    "announcements": "کانال رسمی اطلاع‌رسانی",
    "management": "گروه مدیریت و گزارش‌ها",
    "unknown": "تعیین نشده",
}
CHAT_PURPOSE_ICON = {"class": "🏫", "teachers": "👨‍🏫", "mentor_team": "🤝", "announcements": "📢",
                     "management": "🧭", "unknown": "❔"}

MSG_CATEGORY_LABEL = {
    "absence_notice": "اطلاع غیبت",
    "late_notice": "اطلاع تأخیر",
    "cancel_request": "درخواست لغو جلسه",
    "reschedule_request": "درخواست جابجایی",
    "academic": "وضعیت درسی",
    "behavior": "رفتاری/انگیزشی",
    "technical": "مشکل فنی",
    "admin": "اداری/مالی",
    "feedback": "بازخورد",
    "other": "سایر",
}
URGENCY_LABEL = {"low": "عادی", "normal": "معمولی", "high": "فوری"}

# event type -> (icon, label)
EVENTS: dict[str, tuple[str, str]] = {
    "class.created": ("🆕", "کلاس جدید ثبت شد"),
    "class.updated": ("✏️", "مشخصات کلاس تغییر کرد"),
    "class.starting_soon": ("🚀", "شروع کلاس نزدیک است"),
    "class.started": ("▶️", "کلاس شروع شد"),
    "class.last_session_soon": ("🏁", "آخرین جلسه نزدیک است"),
    "class.finished": ("🎓", "کلاس به پایان رسید"),
    "class.extended": ("➕", "جلسه به انتهای دوره اضافه شد"),
    "session.reminder": ("🔔", "یادآوری جلسه"),
    "session.started": ("▶️", "جلسه شروع شد"),
    "session.held": ("✅", "جلسه برگزار شد"),
    "session.teacher_late": ("⏱", "تأخیر مدرس"),
    "session.delay_announced": ("⏳", "اعلام تأخیر از طرف مدرس"),
    "session.cancelled": ("❌", "جلسه لغو شد"),
    "session.rescheduled": ("🔀", "زمان جلسه تغییر کرد"),
    "session.makeup_scheduled": ("🔁", "جلسه جبرانی تعیین شد"),
    "session.extra_added": ("➕", "جلسه اضافه شد"),
    "session.not_reported": ("🕳", "جلسه گزارش نشد"),
    "session.status_asked": ("❓", "وضعیت جلسه پرسیده شد"),
    "attendance.recorded": ("📋", "حضور و غیاب ثبت شد"),
    "attendance.absent": ("🚷", "غیبت دانشجو"),
    "attendance.late": ("⏰", "تأخیر دانشجو"),
    "attendance.prenotified": ("📨", "اطلاع قبلی غیبت/تأخیر"),
    "attendance.unnotified": ("⚠️", "غیبت بدون اطلاع"),
    "attendance.mentor_ack": ("📞", "پیگیری منتور"),
    "verification.requested": ("🔎", "درخواست صحت‌سنجی"),
    "verification.answered": ("🗳", "پاسخ صحت‌سنجی"),
    "verification.expired": ("⌛️", "صحت‌سنجی بی‌پاسخ ماند"),
    "verification.consensus": ("🤝", "صحت‌سنجی هم‌نظر"),
    "verification.mismatch": ("⚠️", "مغایرت در صحت‌سنجی"),
    "verification.insufficient": ("❔", "پاسخ کافی برای صحت‌سنجی نیامد"),
    "explanation.requested": ("📝", "درخواست توضیح"),
    "explanation.answered": ("💬", "پاسخ درخواست توضیح"),
    "explanation.expired": ("⌛️", "درخواست توضیح بی‌پاسخ ماند"),
    "incident.opened": ("📂", "پرونده باز شد"),
    "incident.resolved": ("✔️", "پرونده رسیدگی شد"),
    "incident.note": ("🗒", "یادداشت روی پرونده"),
    "request.created": ("📮", "درخواست تغییر ثبت شد"),
    "request.approved": ("👍", "درخواست تأیید شد"),
    "request.rejected": ("👎", "درخواست رد شد"),
    "message.sent": ("✉️", "پیام بین کادر"),
    "staff.teacher_changed": ("🔄", "تغییر مدرس"),
    "staff.mentor_changed": ("🔄", "تغییر منتور"),
    "staff.assigned": ("📌", "تخصیص کادر"),
    "enrollment.created": ("🧾", "ثبت‌نام دانشجو"),
    "enrollment.dropped": ("🚪", "انصراف دانشجو"),
    "user.created": ("👤", "حساب کاربری ساخته شد"),
    "user.linked": ("🔗", "حساب به تلگرام وصل شد"),
    "user.updated": ("✏️", "حساب کاربری تغییر کرد"),
    "user.join_request": ("🙋", "درخواست عضویت از تلگرام"),
    "assistant.request": ("💬", "درخواست به زبان طبیعی"),
    "team.updated": ("🤝", "تیم منتورها تغییر کرد"),
    "chat.added": ("➕", "گروه/کانال اضافه شد (کاربرد تعیین نشده)"),
    "chat.linked": ("🔗", "گروه/کانال متصل شد"),
    "chat.unlinked": ("✂️", "اتصال گروه/کانال قطع شد"),
    "announcement.sent": ("📣", "اطلاعیه ارسال شد"),
    "import.applied": ("📥", "ورود اطلاعات از فایل"),
    "persona.note": ("🧠", "یادداشت پرسونا"),
    "persona.analyzed": ("🧠", "تحلیل هوشمند پرسونا"),
    "group.report": ("📡", "گزارش از داخل گروه"),
    "settings.changed": ("⚙️", "تنظیمات تغییر کرد"),
    "content.posted": ("📚", "محتوای جلسه منتشر شد"),
    "content.missing": ("📭", "محتوای جلسه ثبت نشد"),
    "digest.sent": ("🗞", "گزارش روزانه"),
    "holiday.applied": ("🏖", "تعطیلی اعمال شد"),
}


def event_label(t: str) -> str:
    icon, label = EVENTS.get(t, ("•", t))
    return f"{icon} {label}"


def roles_label(roles: list[str] | tuple[str, ...]) -> str:
    return "، ".join(ROLE_LABEL.get(r, r) for r in roles) or "بدون نقش"


def primary_role(roles: list[str] | tuple[str, ...]) -> str | None:
    for r in ROLES:
        if r in (roles or []):
            return r
    return None

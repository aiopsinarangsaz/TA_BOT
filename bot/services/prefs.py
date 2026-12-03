"""Runtime switches an admin can change from the bot (stored in the settings table)."""
from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import Setting

DEFAULTS: dict[str, Any] = {
    # which new classes get a public card in the announcements channel: all | group_semi | off
    "channel_new_class": "group_semi",
    # post finished-class notice to the announcements channel
    "channel_finished_class": False,
    # blind verification for cancellations
    "verification": True,
    # rewrite staff messages with the language model before sending
    "llm_rewrite": True,
    # direct messages to managers for disputes / unreported sessions (besides the management group)
    "managers_dm": True,
    # ask teachers to post session content after class
    "content_reminders": True,
    # tell the class group when the teacher announces a delay
    "class_group_delay_notice": True,
    # read every message in class groups (needs privacy mode off in BotFather) and pass absence/lateness
    # notes from students or parents to the mentor; when off, only /report, replies and mentions are read
    "group_listen": False,
}

LABELS = {
    "channel_new_class": "📢 کارت کلاس جدید در کانال رسمی",
    "channel_finished_class": "🎓 اعلام پایان کلاس در کانال رسمی",
    "verification": "🔎 صحت‌سنجی کور لغو جلسات",
    "llm_rewrite": "✨ بازنویسی هوشمند پیام‌های کادر",
    "managers_dm": "🧭 پیام مستقیم مغایرت‌ها به مدیر و معاون",
    "content_reminders": "📚 یادآوری ثبت محتوای جلسه به مدرس",
    "class_group_delay_notice": "⏳ اعلام تأخیر مدرس در گروه کلاس",
    "group_listen": "👂 خواندن پیام‌های گروه کلاس (غیبت/تأخیر دانشجو)",
}

CHOICES = {"channel_new_class": [("all", "همه کلاس‌ها"), ("group_semi", "فقط گروهی و نیمه‌خصوصی"), ("off", "خاموش")]}


async def get(s: AsyncSession, key: str) -> Any:
    row = await s.get(Setting, key)
    if row is None:
        return DEFAULTS.get(key)
    return row.value


async def put(s: AsyncSession, key: str, value: Any) -> None:
    row = await s.get(Setting, key)
    if row is None:
        s.add(Setting(key=key, value=value))
    else:
        row.value = value


async def all_values(s: AsyncSession) -> dict[str, Any]:
    return {k: await get(s, k) for k in DEFAULTS}

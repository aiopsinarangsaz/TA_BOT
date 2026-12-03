"""Bring over what the previous bot knew: its groups/channels and the Telegram ids of staff who signed in.

Input is the previous bot's `data` folder (state.json, teachers.json). Classes, schedules and passwords are
not imported: classes come from the CSV/Excel import, and staff sign in with Telegram now.
"""
from __future__ import annotations

import json
from pathlib import Path

from sqlalchemy import select

from ..db.models import Chat, Klass, User
from ..ingest.classes_csv import match_user
from ..ui.fa import utcnow
from .catalog import ADMIN, TEACHER
from .unit import Unit

OLD_ROLES = {"teacher": TEACHER, "admin": ADMIN}


def read_folder(folder: Path) -> tuple[dict, dict]:
    def load(name: str) -> dict:
        p = folder / name
        if not p.is_file():
            return {}
        data = json.loads(p.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    return load("state.json"), load("teachers.json")


async def import_old(u: Unit, state: dict, teachers: dict) -> dict:
    """Idempotent: running it again changes nothing."""
    stats = {"chats": 0, "chats_known": 0, "staff": 0, "staff_known": 0}
    for c in (state.get("chats") or {}).values():
        try:
            cid = int(c.get("chat_id"))
        except (TypeError, ValueError):
            continue
        if (await u.s.execute(select(Chat.id).where(Chat.tg_chat_id == cid))).first():
            stats["chats_known"] += 1
            continue
        code = str(c.get("class_code") or "").strip()
        k = (await u.s.execute(select(Klass).where(Klass.code == code))).scalar_one_or_none() if code else None
        title = str(c.get("title") or cid)
        ch = Chat(tg_chat_id=cid, title=title, type=str(c.get("type") or "group")[:16],
                  purpose="class" if k else "unknown", class_id=k.id if k else None,
                  status="linked" if k else "pending", linked_at=utcnow() if k else None)
        u.s.add(ch)
        await u.s.flush()
        await u.emit("chat.linked" if k else "chat.added", f"«{title}» از ربات قبلی آمد"
                     + (f" و به کلاس {k.code} وصل شد" if k else "؛ کاربردش باید تعیین شود"),
                     class_id=k.id if k else None, payload={"chat": ch.id, "old_class_code": code or None, "how": "old_bot"})
        stats["chats"] += 1

    people = teachers.get("teachers") or {}
    for tg, sess in (state.get("sessions") or {}).items():
        try:
            tg_id = int(tg)
        except (TypeError, ValueError):
            continue
        old = people.get(str((sess or {}).get("username") or ""))
        if not old or not old.get("name"):
            continue
        roles = [OLD_ROLES[r] for r in [old.get("role")] if r in OLD_ROLES] or [TEACHER]
        if (await u.s.execute(select(User.id).where(User.tg_id == tg_id))).first():
            stats["staff_known"] += 1
            continue
        user = await match_user(u.s, old["name"])
        if user is not None and user.tg_id:
            stats["staff_known"] += 1
            continue
        if user is None:
            user = User(full_name=old["name"], roles=roles, external_ref=old["name"])
            u.s.add(user)
        else:
            user.roles = list(dict.fromkeys(list(user.roles or []) + roles))
        user.tg_id, user.active, user.linked_at = tg_id, True, utcnow()
        user.invite_code = None
        await u.s.flush()
        await u.emit("user.linked", f"{user.full_name} با حساب تلگرامِ ربات قبلی وصل شد", subject_user_id=user.id,
                     payload={"how": "old_bot", "old_username": sess.get("username")})
        stats["staff"] += 1
    return stats
